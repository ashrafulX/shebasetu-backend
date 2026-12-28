from datetime import datetime, time, timedelta

from django.db import IntegrityError, transaction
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
            .select_related('user', 'clinic')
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
    def slots(schedule, target_date, taken=None, leaves=None):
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
            elif any(leave.covers(target_date, start) for leave in leaves):
                state = 'doctor_away'
            elif target_date < now.date() or (target_date == now.date() and start <= now.time()):
                state = 'past'
            else:
                state = 'available'
            result.append({'serial': serial, 'start_time': start, 'status': state})
        return result

    @staticmethod
    def day(doctor, target_date):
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
                ),
            }
            for schedule in schedules
        ]


class ScheduleService:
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
        doctor = lock_doctor(data.get('doctor', schedule.doctor).pk)
        weekday = data.get('weekday', schedule.weekday)
        start_time = data.get('start_time', schedule.start_time)
        end_time = data.get('end_time', schedule.end_time)
        is_active = data.get('is_active', schedule.is_active)

        if is_active:
            ScheduleService._ensure_no_overlap(
                doctor, weekday, start_time, end_time, exclude_id=schedule.pk,
            )

        changes = AuditService.diff(schedule, data)
        for field, value in data.items():
            setattr(schedule, field, value)
        try:
            with transaction.atomic():
                schedule.save()
        except IntegrityError:
            raise ConflictError('Schedule could not be updated due to a conflict.', code='schedule_conflict')
        schedule.doctor = doctor
        if changes:
            AuditService.record(actor, 'schedule.updated', schedule, changes=changes, branch_id=doctor.branch_id)
        return schedule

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

        displace_statuses = (
            Appointment.OPEN
            if is_emergency
            else (Appointment.BOOKED, Appointment.CHECKED_IN)
        )
        affected_qs = Appointment.objects.filter(
            doctor=doctor,
            date__range=(max(start_date, today), end_date),
            status__in=displace_statuses,
        )
        if not is_emergency and start_time and end_time:
            affected_qs = affected_qs.filter(start_time__gte=start_time, start_time__lt=end_time)

        affected = list(
            affected_qs.select_for_update(of=('self',)).only('id', 'patient_id', 'date', 'start_time', 'serial')
        )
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
        return leave, len(affected)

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

        leave.is_active = False
        leave.save(update_fields=['is_active'])
        leave.doctor = doctor
        AuditService.record(actor, 'leave.cancelled', leave, branch_id=doctor.branch_id)
        return leave
