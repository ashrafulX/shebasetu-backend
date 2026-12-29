from datetime import datetime, time, timedelta

from django.db import IntegrityError, transaction
from django.db.models import Q
from django.http import Http404
from django.utils import timezone

from api.exceptions import BusinessRuleError, ConflictError
from audit.services import AuditService
from clinic.models import Doctor, DoctorLeave, DoctorSchedule
from users.models import User


def lock_doctor(doctor_id):
    try:
        return (
            Doctor.objects.select_for_update(of=('self',))
            .select_related('user', 'clinic', 'branch')
            .get(pk=doctor_id)
        )
    except Doctor.DoesNotExist:
        raise BusinessRuleError('Doctor does not exist.', code='doctor_not_found')


class SlotService:
    @staticmethod
    def grid(schedule):
        slots = []
        serial = 1
        cursor = datetime.combine(datetime.min, schedule.start_time)
        end = datetime.combine(datetime.min, schedule.end_time)
        step = timedelta(minutes=schedule.slot_minutes)
        while cursor + step <= end:
            slots.append((serial, cursor.time()))
            serial += 1
            cursor += step
        return slots

    @staticmethod
    def end_of(start_time, minutes):
        """A slot never passes midnight; the last one of the day may end exactly there."""
        end = datetime.combine(datetime.min, start_time) + timedelta(minutes=minutes)
        return end.time() if end.date() == datetime.min.date() else time.max

    @staticmethod
    def slots(schedule, target_date, taken=None, leaves=None, own_visits=()):
        if taken is None:
            from appointment.models import Appointment
            taken = set(
                Appointment.objects.filter(
                    schedule=schedule,
                    date=target_date,
                    status__in=Appointment.HOLDS_SLOT,
                ).values_list('start_time', flat=True)
            )
        if leaves is None:
            leaves = list(
                DoctorLeave.objects.filter(
                    doctor_id=schedule.doctor_id,
                    is_active=True,
                    start_date__lte=target_date,
                    end_date__gte=target_date,
                )
            )
        now = timezone.localtime()
        result = []
        for serial, start in SlotService.grid(schedule):
            if start in taken:
                state = 'taken'
            elif any(leave.covers(target_date, start, schedule.slot_minutes) for leave in leaves):
                state = 'doctor_away'
            elif target_date < now.date() or (target_date == now.date() and start <= now.time()):
                state = 'past'
            elif any(
                begin < SlotService.end_of(start, schedule.slot_minutes) and start < end
                for doctor_id, begin, end in own_visits if doctor_id != schedule.doctor_id
            ):
                state = 'own_visit'
            else:
                state = 'available'
            result.append({'serial': serial, 'start_time': start, 'status': state})
        return result

    @staticmethod
    def day(doctor, target_date, own_visits=()):
        from appointment.models import Appointment

        schedules = list(
            DoctorSchedule.objects.filter(
                doctor=doctor,
                weekday=target_date.weekday(),
                is_active=True,
            ).order_by('start_time')
        )
        taken_by_schedule = {}
        leaves = []
        if schedules:
            rows = Appointment.objects.filter(
                schedule_id__in=[s.id for s in schedules],
                date=target_date,
                status__in=Appointment.HOLDS_SLOT,
            ).values_list('schedule_id', 'start_time')
            for sched_id, start in rows:
                taken_by_schedule.setdefault(sched_id, set()).add(start)

            leaves = list(
                DoctorLeave.objects.filter(
                    doctor=doctor,
                    is_active=True,
                    start_date__lte=target_date,
                    end_date__gte=target_date,
                )
            )

        return [
            {
                'schedule_id': schedule.id,
                'clinic_id': doctor.clinic_id,
                'clinic_name': doctor.clinic.name,
                'room': schedule.room,
                'slot_minutes': schedule.slot_minutes,
                'slots': SlotService.slots(
                    schedule,
                    target_date,
                    taken=taken_by_schedule.get(schedule.id, set()),
                    leaves=leaves,
                    own_visits=own_visits,
                ),
            }
            for schedule in schedules
        ]


class ScheduleService:
    SLOT_FIELDS = {'weekday', 'start_time', 'end_time', 'slot_minutes', 'is_active'}

    @staticmethod
    def _ensure_no_overlap(doctor, weekday, start_time, end_time, exclude_id=None):
        qs = DoctorSchedule.objects.filter(
            doctor=doctor,
            weekday=weekday,
            is_active=True,
            start_time__lt=end_time,
            end_time__gt=start_time,
        )
        if exclude_id is not None:
            qs = qs.exclude(pk=exclude_id)
        clash = qs.first()
        if clash:
            raise ConflictError(
                f'Doctor already has a session from {clash.start_time:%H:%M} to {clash.end_time:%H:%M} on this day.',
                code='schedule_overlap',
            )

    @staticmethod
    @transaction.atomic
    def create_schedule(actor=None, **data):
        doctor = lock_doctor(data['doctor'].pk)
        if data.get('is_active', True):
            ScheduleService._ensure_no_overlap(
                doctor, data['weekday'], data['start_time'], data['end_time'],
            )
        try:
            with transaction.atomic():
                schedule = DoctorSchedule.objects.create(**data)
        except IntegrityError:
            raise ConflictError('Schedule could not be saved due to a conflict.', code='schedule_conflict')
        schedule.doctor = doctor
        AuditService.record(actor, 'schedule.created', schedule, branch_id=doctor.branch_id)
        return schedule

    @staticmethod
    @transaction.atomic
    def update_schedule(schedule, actor=None, **data):
        if 'doctor' in data and data['doctor'].pk != schedule.doctor_id:
            raise BusinessRuleError(
                'A session cannot move to another doctor. Close it and create a new one.',
                code='doctor_change',
            )
        doctor = lock_doctor(schedule.doctor_id)
        schedule = DoctorSchedule.objects.get(pk=schedule.pk)
        changes = AuditService.diff(schedule, data)
        for field, value in data.items():
            setattr(schedule, field, value)
        schedule.doctor = doctor
        if not changes:
            return schedule

        if schedule.is_active:
            ScheduleService._ensure_no_overlap(
                doctor, schedule.weekday, schedule.start_time, schedule.end_time, exclude_id=schedule.pk,
            )
        affects_slots = not ScheduleService.SLOT_FIELDS.isdisjoint(changes)
        if affects_slots:
            ScheduleService._ensure_session_not_running(schedule)
        try:
            with transaction.atomic():
                schedule.save()
        except IntegrityError:
            raise ConflictError('Schedule could not be updated due to a conflict.', code='schedule_conflict')
        if affects_slots:
            moved, displaced = ScheduleService._realign_appointments(schedule, doctor)
            changes.update(renumbered_appointments=moved, displaced_appointments=displaced)
            ScheduleService._tell_team(
                actor,
                doctor,
                'Doctor Schedule Changed',
                f'{schedule}. {displaced} patient(s) must reschedule and {moved} got a new serial number.',
            )
        AuditService.record(actor, 'schedule.updated', schedule, changes=changes, branch_id=doctor.branch_id)
        return schedule

    @staticmethod
    def _tell_team(actor, doctor, title, body):
        """Let the doctor and the desk of that branch know, except whoever made the change."""
        from notification.models import Notification
        from notification.services import NotificationService

        desk = Q(role=User.STAFF) & (Q(branch=doctor.branch_id) | Q(branch__isnull=True))
        team = User.objects.filter(Q(pk=doctor.user_id) | desk, is_active=True)
        if actor:
            team = team.exclude(pk=actor.pk)
        NotificationService.notify_users(team, title, body, kind=Notification.URGENT)

    @staticmethod
    def _ensure_session_not_running(schedule):
        from appointment.models import Appointment

        started = Appointment.objects.filter(
            schedule=schedule,
            date=timezone.localdate(),
            status__in=set(Appointment.HOLDS_SLOT) - {Appointment.BOOKED},
        ).exists()
        if started:
            raise ConflictError(
                "Today's session has already started. Record a leave to stop it now, or change the time tomorrow.",
                code='session_in_progress',
            )

    @staticmethod
    def _realign_appointments(schedule, doctor):
        """Fit booked patients into the changed session; displace and inform those who no longer fit."""
        from appointment.models import Appointment
        from notification.models import Notification
        from notification.services import NotificationService

        serials = {start: serial for serial, start in SlotService.grid(schedule)}
        booked = Appointment.objects.select_for_update(of=('self',)).filter(
            schedule=schedule, date__gte=timezone.localdate(), status=Appointment.BOOKED,
        )
        renumbered, displaced, notifications = [], [], []
        for appt in booked:
            when = f'{appt.date:%d %b %Y} at {appt.start_time:%I:%M %p}'
            fits = schedule.is_active and appt.date.weekday() == schedule.weekday and appt.start_time in serials
            if not fits:
                displaced.append(appt.pk)
                notifications.append({
                    'patient_id': appt.patient_id,
                    'title': 'Doctor Schedule Changed',
                    'body': (
                        f'{doctor.name} changed their schedule, so your appointment on {when} '
                        f'cannot take place. Please reschedule for another available slot.'
                    ),
                    'kind': Notification.URGENT,
                })
            elif appt.serial != serials[appt.start_time]:
                appt.serial = serials[appt.start_time]
                renumbered.append(appt)
                notifications.append({
                    'patient_id': appt.patient_id,
                    'title': 'Your Serial Number Changed',
                    'body': (
                        f'Your appointment with {doctor.name} on {when} is unchanged, '
                        f'but your serial is now #{appt.serial}.'
                    ),
                    'kind': Notification.INFO,
                })
        now = timezone.now()
        for appt in renumbered:
            appt.updated_at = now
        Appointment.objects.bulk_update(renumbered, ['serial', 'updated_at'])
        Appointment.objects.filter(pk__in=displaced).update(
            status=Appointment.NEEDS_RESCHEDULE, cancel_reason='Doctor schedule changed', updated_at=now,
        )
        NotificationService.notify_many(notifications)
        return len(renumbered), len(displaced)

    @staticmethod
    @transaction.atomic
    def add_leave(
        actor,
        doctor_id,
        start_date,
        end_date,
        reason,
        start_time=None,
        end_time=None,
        is_emergency=False,
    ):
        from appointment.models import Appointment
        from notification.models import Notification
        from notification.services import NotificationService

        doctor = lock_doctor(doctor_id)
        today = timezone.localdate()
        if end_date < today:
            raise BusinessRuleError('Unavailability dates cannot be completely in the past.', code='invalid_dates')
        if (end_date - start_date).days > 90:
            raise BusinessRuleError('Record unavailability in periods of 90 days or less.', code='range_too_long')

        try:
            with transaction.atomic():
                leave = DoctorLeave.objects.create(
                    doctor=doctor,
                    start_date=start_date,
                    end_date=end_date,
                    start_time=start_time,
                    end_time=end_time,
                    reason=reason,
                    is_emergency=is_emergency,
                    created_by=actor,
                )
        except IntegrityError:
            raise ConflictError('Could not save unavailability record.', code='leave_conflict')

        if is_emergency:
            ScheduleService._finish_recorded_visit(actor, doctor)

        # In an emergency the doctor is gone for the day, so everybody still open is displaced.
        candidates = (
            Appointment.objects.select_for_update(of=('self',))
            .filter(
                doctor=doctor,
                date__range=(max(start_date, today), end_date),
                status__in=Appointment.OPEN if is_emergency else (Appointment.BOOKED, Appointment.CHECKED_IN),
            )
            .select_related('schedule')
        )
        affected = [
            appt for appt in candidates
            if is_emergency or leave.covers(appt.date, appt.start_time, appt.schedule.slot_minutes)
        ]
        if affected:
            update_kwargs = {
                'status': Appointment.NEEDS_RESCHEDULE,
                'cancel_reason': reason[:300],
                'updated_at': timezone.now(),
            }
            if is_emergency:
                update_kwargs['called_at'] = None
            Appointment.objects.filter(pk__in=[a.pk for a in affected]).update(**update_kwargs)

            if is_emergency:
                notifications = [
                    {
                        'patient_id': appt.patient_id,
                        'title': 'Emergency: Doctor Unavailable',
                        'body': (
                            f'We are very sorry — {doctor.name} had to take an emergency leave ({reason}). '
                            f'Your appointment on {appt.date:%d %b %Y} at {appt.start_time:%I:%M %p} '
                            f'(Serial #{appt.serial}) cannot proceed. Please reschedule or book another available slot.'
                        ),
                        'kind': Notification.URGENT,
                    }
                    for appt in affected
                ]
            else:
                notifications = [
                    {
                        'patient_id': appt.patient_id,
                        'title': 'Doctor Unavailable',
                        'body': (
                            f'We are sorry — {doctor.name} will not be available on {appt.date:%d %b %Y} '
                            f'at {appt.start_time:%I:%M %p} ({reason}). '
                            f'Please reschedule or book another available slot.'
                        ),
                        'kind': Notification.URGENT,
                    }
                    for appt in affected
                ]
            NotificationService.notify_many(notifications)

        leave.doctor = doctor
        AuditService.record(
            actor,
            'leave.emergency' if is_emergency else 'leave.created',
            leave,
            changes={'affected_appointments': len(affected)},
            reason=reason,
            branch_id=doctor.branch_id,
        )
        ScheduleService._tell_team(
            actor,
            doctor,
            'Emergency: Doctor Unavailable' if is_emergency else 'Doctor Unavailable',
            f'{doctor.name} is unavailable {ScheduleService._period(leave)} ({reason}). '
            f'{len(affected)} patient(s) were asked to reschedule.',
        )
        return leave, len(affected)

    @staticmethod
    def _period(leave):
        days = f'{leave.start_date:%d %b %Y}'
        if leave.end_date != leave.start_date:
            days += f' to {leave.end_date:%d %b %Y}'
        if leave.start_time:
            days += f', {leave.start_time:%I:%M %p} to {leave.end_time:%I:%M %p}'
        return days

    @staticmethod
    def _finish_recorded_visit(actor, doctor):
        """A patient whose notes are already written has been seen: complete and bill, do not displace."""
        from appointment.models import Appointment
        from appointment.services import QueueService

        seen = Appointment.objects.filter(
            doctor=doctor,
            date=timezone.localdate(),
            status=Appointment.IN_CONSULTATION,
            consultation__isnull=False,
        ).values_list('pk', flat=True)
        for appointment_id in list(seen):
            QueueService.complete(actor, appointment_id)

    @staticmethod
    def emergency_leave(actor, doctor_id, reason, end_date=None):
        now = timezone.localtime()
        today = now.date()
        target_end = end_date or today
        if target_end < today:
            raise BusinessRuleError('End date cannot be in the past.', code='invalid_dates')

        start_time = None
        end_time = None
        if target_end == today:
            current_time = now.time().replace(microsecond=0)
            if current_time < time(23, 59, 59):
                start_time = current_time
                end_time = time(23, 59, 59)

        return ScheduleService.add_leave(
            actor=actor,
            doctor_id=doctor_id,
            start_date=today,
            end_date=target_end,
            reason=reason,
            start_time=start_time,
            end_time=end_time,
            is_emergency=True,
        )

    @staticmethod
    @transaction.atomic
    def cancel_leave(actor, leave_id):
        doctor_id = (
            DoctorLeave.objects.filter(pk=leave_id)
            .values_list('doctor_id', flat=True)
            .first()
        )
        if doctor_id is None:
            raise Http404('Leave record not found.')

        doctor = lock_doctor(doctor_id)
        if not actor.is_superuser and actor.role == User.DOCTOR and doctor.user_id != actor.id:
            raise Http404('Leave record not found.')

        try:
            leave = DoctorLeave.objects.select_for_update(of=('self',)).get(pk=leave_id)
        except DoctorLeave.DoesNotExist:
            raise Http404('Leave record not found.')

        leave.doctor = doctor
        if not leave.is_active:
            return leave
        leave.is_active = False
        leave.save(update_fields=['is_active'])
        AuditService.record(actor, 'leave.cancelled', leave, branch_id=doctor.branch_id)
        ScheduleService._announce_return(actor, leave, doctor)
        return leave

    @staticmethod
    def _announce_return(actor, leave, doctor):
        """Tell patients this leave displaced, if their time is still ahead and no other leave covers it."""
        from appointment.models import Appointment
        from notification.models import Notification
        from notification.services import NotificationService

        now = timezone.localtime()
        if leave.end_date < now.date():
            return
        other_leaves = list(DoctorLeave.objects.filter(doctor=doctor, is_active=True, end_date__gte=now.date()))
        displaced = Appointment.objects.filter(
            doctor=doctor,
            status=Appointment.NEEDS_RESCHEDULE,
            cancel_reason=leave.reason[:300],
            date__range=(max(leave.start_date, now.date()), leave.end_date),
            schedule__is_active=True,
        ).select_related('schedule')
        NotificationService.notify_many([
            {
                'patient_id': appt.patient_id,
                'title': 'Doctor Available Again',
                'body': (
                    f'{doctor.name} is available again on {appt.date:%d %b %Y}. If you still want to come at '
                    f'{appt.start_time:%I:%M %p}, please reschedule to that time before someone else takes it.'
                ),
                'kind': Notification.URGENT,
            }
            for appt in displaced
            if (appt.date, appt.start_time) > (now.date(), now.time())
            and not any(
                other.covers(appt.date, appt.start_time, appt.schedule.slot_minutes) for other in other_leaves
            )
        ])
        ScheduleService._tell_team(
            actor, doctor, 'Doctor Available Again', f'{doctor.name} cancelled the leave of {ScheduleService._period(leave)}.',
        )
