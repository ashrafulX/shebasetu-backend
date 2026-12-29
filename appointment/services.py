from datetime import datetime, timedelta

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, transaction
from django.http import Http404
from django.utils import timezone

from api.exceptions import BusinessRuleError, ConflictError
from api.permissions import can_use_branch
from appointment.models import Appointment, Consultation, ConsultationRevision
from audit.services import AuditService
from clinic.models import DoctorLeave, DoctorSchedule
from clinic.services import SlotService, lock_doctor
from patient.models import Patient
from users.models import User

BOOKING_HORIZON_DAYS = 30
MAX_MISSED_CALLS = 3
MAX_UPCOMING_BOOKINGS = 5


class AppointmentService:
    @staticmethod
    def _explain_integrity_error(error):
        text = str(error)
        if 'one_consultation_at_a_time' in text:
            return ConflictError(
                'Another patient is already in consultation with this doctor.',
                code='consultation_open',
            )
        if 'one_active_visit_per_doctor_day' in text or (
            'patient_id' in text and 'doctor_id' in text and 'date' in text
        ):
            return ConflictError(
                'There is already an appointment with this doctor on this day. '
                'Another doctor can be booked for the same day at a different time.',
                code='already_booked',
            )
        if 'patient_not_in_two_places' in text or (
            'patient_id' in text and 'date' in text and 'start_time' in text
        ):
            return ConflictError(
                'There is already another appointment at this time. Please choose a different time.',
                code='already_booked',
            )
        return ConflictError(
            'This slot was just booked by someone else. Please choose another time.',
            code='slot_unavailable',
        )

    @staticmethod
    def _lock_for_update(appointment_id):
        try:
            doctor_id = (
                Appointment.objects.filter(pk=appointment_id)
                .values_list('doctor_id', flat=True)
                .first()
            )
        except (ValueError, DjangoValidationError):
            raise Http404('Appointment not found.')

        if doctor_id is None:
            raise Http404('Appointment not found.')

        lock_doctor(doctor_id)
        try:
            return (
                Appointment.objects.select_for_update(of=('self',))
                .select_related('patient__user', 'doctor__user', 'clinic', 'branch', 'schedule')
                .get(pk=appointment_id)
            )
        except Appointment.DoesNotExist:
            raise Http404('Appointment not found.')

    @staticmethod
    def _check_access(actor, appointment):
        """404 unless the actor may handle this appointment. Returns whether they act as staff."""
        if actor.is_superuser or actor.role in (User.STAFF, User.ADMIN):
            if not can_use_branch(actor, appointment.branch_id):
                raise Http404('Appointment not found.')
            return True
        if actor.id not in (appointment.patient.user_id, appointment.doctor.user_id):
            raise Http404('Appointment not found.')
        return False

    @staticmethod
    def _move(appointment, new_status, **fields):
        allowed = Appointment.TRANSITIONS.get(appointment.status, set())
        if new_status not in allowed:
            raise ConflictError(
                f'This appointment is already {appointment.get_status_display().lower()}.',
                code='invalid_status',
                current_status=appointment.status,
            )
        appointment.status = new_status
        update_fields = ['status', 'updated_at']
        for field, value in fields.items():
            setattr(appointment, field, value)
            update_fields.append(field)
        try:
            with transaction.atomic():
                appointment.save(update_fields=update_fields)
        except IntegrityError as err:
            raise AppointmentService._explain_integrity_error(err)
        return appointment

    @staticmethod
    def visits_on(target_date, **patient):
        """Open visits of one patient on a day, as (doctor, start, end)."""
        rows = Appointment.objects.filter(
            date=target_date,
            status__in=(Appointment.BOOKED, Appointment.CHECKED_IN, Appointment.IN_CONSULTATION),
            **patient,
        ).values_list('doctor_id', 'start_time', 'schedule__slot_minutes')
        return [(doctor_id, start, SlotService.end_of(start, minutes)) for doctor_id, start, minutes in rows]

    @staticmethod
    def _check_other_visits(patient_id, schedule, target_date, start_time):
        """Different doctors on one day are fine, as long as the times do not cross."""
        # Locking the patient makes parallel requests for different doctors see each other.
        Patient.objects.select_for_update(no_key=True).get(pk=patient_id)
        end_time = SlotService.end_of(start_time, schedule.slot_minutes)
        for doctor_id, start, end in AppointmentService.visits_on(target_date, patient_id=patient_id):
            if doctor_id != schedule.doctor_id and start < end_time and start_time < end:
                raise ConflictError(
                    f'There is already another appointment at {f"{start:%I:%M %p}".lstrip("0")} on this day. '
                    'Please choose a different time.',
                    code='already_booked',
                )

    @staticmethod
    def _claim_slot(schedule_id, target_date, start_time, locked_doctor=None):
        if locked_doctor is None:
            doctor_id = (
                DoctorSchedule.objects.filter(pk=schedule_id)
                .values_list('doctor_id', flat=True)
                .first()
            )
            if doctor_id is None:
                raise BusinessRuleError('This schedule does not exist.', code='schedule_not_found')
            doctor = lock_doctor(doctor_id)
        else:
            doctor = locked_doctor

        try:
            schedule = DoctorSchedule.objects.get(pk=schedule_id)
        except DoctorSchedule.DoesNotExist:
            raise BusinessRuleError('This schedule does not exist.', code='schedule_not_found')

        if locked_doctor is not None and schedule.doctor_id != locked_doctor.pk:
            raise BusinessRuleError(
                'Choose a schedule belonging to the same doctor, or cancel and book a new appointment.',
                code='different_doctor',
            )

        branch_closed = doctor.branch is not None and not doctor.branch.is_active
        if (
            branch_closed
            or not schedule.is_active
            or not doctor.is_active
            or not doctor.clinic.is_active
            or not doctor.user.is_active
        ):
            raise ConflictError('This chamber session is currently unavailable.', code='session_closed')

        if target_date.weekday() != schedule.weekday:
            raise BusinessRuleError('Doctor does not sit on this day.', code='invalid_day')

        today = timezone.localdate()
        if target_date < today:
            raise BusinessRuleError('Cannot book an appointment in the past.', code='slot_past')
        if target_date > today + timedelta(days=BOOKING_HORIZON_DAYS):
            raise BusinessRuleError(
                f'Appointments can only be booked up to {BOOKING_HORIZON_DAYS} days ahead.',
                code='beyond_horizon',
            )

        slots = SlotService.slots(schedule, target_date)
        slot = next((s for s in slots if s['start_time'] == start_time), None)
        if not slot:
            raise BusinessRuleError(
                f'Time must be a valid slot between {schedule.start_time:%H:%M} and {schedule.end_time:%H:%M}.',
                code='invalid_slot',
            )
        if slot['status'] == 'past':
            raise BusinessRuleError('This time slot has already passed.', code='slot_past')
        if slot['status'] != 'available':
            free = [s for s in slots if s['status'] == 'available']
            free.sort(key=lambda s: abs(s['serial'] - slot['serial']))
            alternatives = [
                f"{s['start_time']:%H:%M}"
                for s in sorted(free[:4], key=lambda s: s['serial'])
            ]
            if slot['status'] == 'doctor_away':
                raise ConflictError(
                    'Doctor is unavailable at this time.',
                    code='doctor_unavailable',
                    alternatives=alternatives,
                )
            raise ConflictError(
                'This slot is already taken. Please choose another available time.',
                code='slot_unavailable',
                alternatives=alternatives,
            )

        return doctor, schedule, slot

    @staticmethod
    @transaction.atomic
    def book(actor, patient, schedule_id, target_date, start_time, reason=''):
        doctor, schedule, slot = AppointmentService._claim_slot(schedule_id, target_date, start_time)
        if actor and not can_use_branch(actor, doctor.branch_id):
            raise BusinessRuleError('This doctor sits at another branch.', code='other_branch')
        AppointmentService._check_other_visits(patient.pk, schedule, target_date, start_time)
        if actor and not actor.is_superuser and actor.role == User.PATIENT:
            upcoming = Appointment.objects.filter(
                patient=patient, status=Appointment.BOOKED, date__gte=timezone.localdate(),
            ).count()
            if upcoming >= MAX_UPCOMING_BOOKINGS:
                raise BusinessRuleError(
                    f'You already have {upcoming} upcoming appointments. Cancel one first, or contact reception.',
                    code='booking_limit',
                )
        try:
            with transaction.atomic():
                appointment = Appointment.objects.create(
                    patient=patient,
                    doctor=doctor,
                    clinic=doctor.clinic,
                    branch=doctor.branch,
                    schedule=schedule,
                    date=target_date,
                    start_time=start_time,
                    serial=slot['serial'],
                    reason=reason,
                    booked_by=actor,
                )
        except IntegrityError as err:
            raise AppointmentService._explain_integrity_error(err)

        appointment.patient = patient
        appointment.doctor = doctor
        appointment.clinic = doctor.clinic
        appointment.schedule = schedule
        AuditService.record(
            actor,
            'appointment.booked',
            appointment,
            changes={'serial': slot['serial'], 'date': str(target_date), 'start_time': str(start_time)},
            reason=reason,
            branch_id=doctor.branch_id,
        )
        return appointment

    @staticmethod
    @transaction.atomic
    def cancel(actor, appointment_id, reason=''):
        appointment = AppointmentService._lock_for_update(appointment_id)
        is_staff_or_admin = AppointmentService._check_access(actor, appointment)

        if not is_staff_or_admin:
            if appointment.status not in (Appointment.BOOKED, Appointment.NEEDS_RESCHEDULE):
                raise ConflictError(
                    f'This appointment is already {appointment.get_status_display().lower()}.',
                    code='invalid_status',
                )
            starts_at = timezone.make_aware(datetime.combine(appointment.date, appointment.start_time))
            if appointment.status == Appointment.BOOKED and starts_at <= timezone.now():
                raise BusinessRuleError(
                    'Cannot cancel an appointment whose time has already passed.',
                    code='appointment_past',
                )

        before = appointment.status
        updated = AppointmentService._move(appointment, Appointment.CANCELLED, cancel_reason=reason[:300])
        AuditService.record(
            actor,
            'appointment.cancelled',
            updated,
            changes={'status': [before, Appointment.CANCELLED]},
            reason=reason,
            branch_id=updated.doctor.branch_id,
        )
        return updated

    @staticmethod
    @transaction.atomic
    def reschedule(actor, appointment_id, schedule_id, target_date, start_time):
        appointment = AppointmentService._lock_for_update(appointment_id)
        AppointmentService._check_access(actor, appointment)

        if appointment.status not in (Appointment.BOOKED, Appointment.NEEDS_RESCHEDULE):
            raise ConflictError(
                'Only an upcoming or displaced appointment can be rescheduled.',
                code='invalid_status',
                current_status=appointment.status,
            )

        doctor, schedule, slot = AppointmentService._claim_slot(
            schedule_id, target_date, start_time, locked_doctor=appointment.doctor,
        )
        AppointmentService._check_other_visits(appointment.patient_id, schedule, target_date, start_time)
        before = f'{appointment.date} {appointment.start_time:%H:%M}'
        appointment.schedule = schedule
        appointment.branch_id = doctor.branch_id
        appointment.date = target_date
        appointment.start_time = start_time
        appointment.serial = slot['serial']
        appointment.status = Appointment.BOOKED
        appointment.cancel_reason = ''
        appointment.checked_in_at = None
        appointment.called_at = None
        appointment.requeued_at = None
        appointment.missed_calls = 0
        try:
            with transaction.atomic():
                appointment.save(update_fields=[
                    'schedule', 'branch', 'date', 'start_time', 'serial', 'status',
                    'cancel_reason', 'checked_in_at', 'called_at', 'requeued_at',
                    'missed_calls', 'updated_at',
                ])
        except IntegrityError as err:
            raise AppointmentService._explain_integrity_error(err)

        from notification.models import Notification
        from notification.services import NotificationService

        NotificationService.notify(
            patient_id=appointment.patient_id,
            title='Appointment Rescheduled',
            body=(
                f'Your appointment with {doctor.name} has been moved to '
                f'{target_date:%d %b %Y} at {start_time:%I:%M %p} (Serial #{slot["serial"]}).'
            ),
            kind=Notification.INFO,
        )
        AuditService.record(
            actor,
            'appointment.rescheduled',
            appointment,
            changes={'slot': [before, f'{target_date} {start_time:%H:%M}'], 'serial': slot['serial']},
            branch_id=doctor.branch_id,
        )
        return appointment

    @staticmethod
    @transaction.atomic
    def check_in(actor, appointment_id):
        appointment = AppointmentService._lock_for_update(appointment_id)
        AppointmentService._check_access(actor, appointment)
        if appointment.date != timezone.localdate():
            raise BusinessRuleError(
                f'This appointment is for {appointment.date:%d %b %Y}, not today.',
                code='not_today',
            )
        # Booked patients were displaced by the leave; this stops missed ones from rejoining an absent doctor's queue.
        leaves = DoctorLeave.objects.filter(
            doctor_id=appointment.doctor_id, is_active=True,
            start_date__lte=appointment.date, end_date__gte=appointment.date,
        )
        if any(
            leave.is_emergency
            or leave.covers(appointment.date, appointment.start_time, appointment.schedule.slot_minutes)
            for leave in leaves
        ):
            raise ConflictError('The doctor is unavailable today. Please book another day.', code='doctor_unavailable')
        before = appointment.status
        is_late = appointment.status == Appointment.NO_SHOW
        now = timezone.now()
        updated = AppointmentService._move(
            appointment,
            Appointment.CHECKED_IN,
            checked_in_at=now,
            requeued_at=now if is_late else None,
            missed_calls=0,
        )
        AuditService.record(
            actor,
            'appointment.checked_in',
            updated,
            changes={'status': [before, Appointment.CHECKED_IN]},
            branch_id=updated.doctor.branch_id,
        )
        return updated


class QueueService:
    @staticmethod
    def _sort_key(appointment):
        return (appointment.requeued_at is not None, appointment.requeued_at or 0, appointment.serial)

    @staticmethod
    def pace(appointments, schedule):
        durations = [
            (a.completed_at - a.called_at).total_seconds() / 60
            for a in appointments
            if a.status == Appointment.COMPLETED and a.called_at and a.completed_at
        ]
        if len(durations) < 3:
            return schedule.slot_minutes
        recent = durations[-8:]
        return min(max(round(sum(recent) / len(recent)), 3), 60)

    @staticmethod
    def compute_state(schedule, target_date, appointments):
        now = timezone.localtime()
        pace_minutes = QueueService.pace(appointments, schedule)
        current = next((a for a in appointments if a.status == Appointment.IN_CONSULTATION), None)
        waiting = sorted(
            (a for a in appointments if a.status == Appointment.CHECKED_IN),
            key=QueueService._sort_key,
        )
        booked = [a for a in appointments if a.status == Appointment.BOOKED]
        line = sorted(waiting + booked, key=QueueService._sort_key)

        session_start = timezone.make_aware(datetime.combine(target_date, schedule.start_time))
        base = max(now, session_start)
        positions = {}
        for index, appt in enumerate(line):
            ahead = index + (1 if current else 0)
            estimate = base + timedelta(minutes=ahead * pace_minutes)
            if appt.status == Appointment.BOOKED:
                slot_dt = timezone.make_aware(datetime.combine(target_date, appt.start_time))
                estimate = max(estimate, slot_dt)
            positions[appt.pk] = {'ahead': ahead, 'estimated_time': estimate}

        return {
            'appointments': sorted(appointments, key=lambda a: a.serial),
            'waiting': waiting,
            'current': current,
            'pace_minutes': pace_minutes,
            'positions': positions,
            'completed': sum(a.status == Appointment.COMPLETED for a in appointments),
        }

    @staticmethod
    def state(schedule, target_date, light=False):
        qs = Appointment.objects.filter(
            schedule=schedule,
            date=target_date,
            status__in=Appointment.HOLDS_SLOT,
        ).order_by('serial')
        if light:
            qs = qs.only(
                'id', 'serial', 'status', 'start_time',
                'called_at', 'completed_at', 'requeued_at',
            )
        else:
            qs = qs.select_related('patient__user', 'doctor__user', 'clinic', 'branch', 'schedule')
        return QueueService.compute_state(schedule, target_date, list(qs))

    @staticmethod
    def today_overview(schedules):
        today = timezone.localdate()
        grouped = {}
        if schedules:
            rows = (
                Appointment.objects.filter(
                    schedule_id__in=[s.id for s in schedules],
                    date=today,
                    status__in=Appointment.HOLDS_SLOT,
                )
                .only(
                    'id', 'schedule_id', 'serial', 'status', 'start_time',
                    'called_at', 'completed_at', 'requeued_at',
                )
                .order_by('schedule_id', 'serial')
            )
            for appt in rows:
                grouped.setdefault(appt.schedule_id, []).append(appt)

        overview = []
        for schedule in schedules:
            state = QueueService.compute_state(schedule, today, grouped.get(schedule.id, []))
            overview.append({
                'id': schedule.id,
                'doctor_id': schedule.doctor_id,
                'doctor_name': schedule.doctor.name,
                'specialty': schedule.doctor.specialty,
                'clinic_id': schedule.doctor.clinic_id,
                'clinic_name': schedule.doctor.clinic.name,
                'branch_id': schedule.doctor.branch_id,
                'branch_name': schedule.doctor.branch.name if schedule.doctor.branch else None,
                'room': schedule.room,
                'start_time': schedule.start_time,
                'end_time': schedule.end_time,
                'now_serving': state['current'].serial if state['current'] else None,
                'waiting_count': len(state['waiting']),
                'completed_count': state['completed'],
                'total_count': len(state['appointments']),
                'pace_minutes': state['pace_minutes'],
            })
        return overview

    @staticmethod
    @transaction.atomic
    def call_next(actor, schedule_id):
        try:
            schedule = DoctorSchedule.objects.select_related('doctor__user', 'doctor__clinic').get(pk=schedule_id)
        except DoctorSchedule.DoesNotExist:
            raise Http404('Schedule not found.')

        if not actor.is_superuser and actor.role == User.DOCTOR and schedule.doctor.user_id != actor.id:
            raise Http404('Schedule not found.')

        lock_doctor(schedule.doctor_id)
        state = QueueService.state(schedule, timezone.localdate(), light=False)
        if state['current']:
            raise ConflictError(
                f"Finish with serial {state['current'].serial} first.",
                code='consultation_open',
            )
        if not state['waiting']:
            raise BusinessRuleError('No checked-in patient is waiting in the queue.', code='queue_empty')

        appointment = AppointmentService._move(
            state['waiting'][0],
            Appointment.IN_CONSULTATION,
            called_at=timezone.now(),
        )
        from notification.models import Notification
        from notification.services import NotificationService

        room_label = schedule.room or 'your doctor room'
        notifications = [
            {
                'patient_id': appointment.patient_id,
                'title': 'It is your turn',
                'body': f'Serial #{appointment.serial}: please go to room {room_label} for {schedule.doctor.name}.',
                'kind': Notification.URGENT,
            }
        ]
        for upcoming in state['waiting'][1:3]:
            notifications.append({
                'patient_id': upcoming.patient_id,
                'title': 'Your turn is coming up',
                'body': (
                    f'Serial #{appointment.serial} is now with {schedule.doctor.name}. '
                    f'Your serial is #{upcoming.serial}; please be ready.'
                ),
                'kind': Notification.INFO,
            })
        # Patients who are not here yet need this most. One message each, or a late patient gets one on every call.
        line = [a for a in state['appointments'] if a.pk != appointment.pk and a.pk in state['positions']]
        line.sort(key=QueueService._sort_key)
        on_the_way = {f'near:{a.pk}:{a.date}': a for a in line[:2] if a.status == Appointment.BOOKED}
        told = Notification.objects.filter(key__in=on_the_way).values_list('key', flat=True) if on_the_way else []
        for key in on_the_way.keys() - set(told):
            upcoming = on_the_way[key]
            notifications.append({
                'patient_id': upcoming.patient_id,
                'title': 'Your turn is near',
                'body': (
                    f'Serial #{appointment.serial} is now with {schedule.doctor.name}. '
                    f'Your serial is #{upcoming.serial}; please come to the front desk now.'
                ),
                'kind': Notification.URGENT,
                'key': key,
            })
        NotificationService.notify_many(notifications)
        AuditService.record(
            actor,
            'appointment.called',
            appointment,
            changes={'serial': appointment.serial, 'status': [Appointment.CHECKED_IN, Appointment.IN_CONSULTATION]},
            branch_id=schedule.doctor.branch_id,
        )
        return appointment

    @staticmethod
    @transaction.atomic
    def complete(actor, appointment_id):
        appointment = AppointmentService._lock_for_update(appointment_id)
        if not actor.is_superuser and actor.role == User.DOCTOR and appointment.doctor.user_id != actor.id:
            raise Http404('Appointment not found.')
        before = appointment.status
        updated = AppointmentService._move(
            appointment,
            Appointment.COMPLETED,
            completed_at=timezone.now(),
        )
        from billing.services import BillingService
        BillingService.bill_appointment(updated)
        AuditService.record(
            actor,
            'appointment.completed',
            updated,
            changes={'status': [before, Appointment.COMPLETED]},
            branch_id=updated.doctor.branch_id,
        )
        return updated

    @staticmethod
    @transaction.atomic
    def skip(actor, appointment_id):
        appointment = AppointmentService._lock_for_update(appointment_id)
        if not actor.is_superuser and actor.role == User.DOCTOR and appointment.doctor.user_id != actor.id:
            raise Http404('Appointment not found.')
        if appointment.status != Appointment.IN_CONSULTATION:
            raise ConflictError('This patient is not currently being called.', code='invalid_status')

        missed = appointment.missed_calls + 1
        if missed >= MAX_MISSED_CALLS:
            updated = AppointmentService._move(
                appointment,
                Appointment.NO_SHOW,
                missed_calls=missed,
            )
            AuditService.record(
                actor,
                'appointment.no_show',
                updated,
                changes={'missed_calls': missed},
                reason='Missed three calls',
                branch_id=updated.doctor.branch_id,
            )
            return updated
        updated = AppointmentService._move(
            appointment,
            Appointment.CHECKED_IN,
            missed_calls=missed,
            requeued_at=timezone.now(),
            called_at=None,
        )
        AuditService.record(
            actor,
            'appointment.skipped',
            updated,
            changes={'missed_calls': missed},
            reason='Absent when called',
            branch_id=updated.doctor.branch_id,
        )
        return updated


class ConsultationService:
    @staticmethod
    @transaction.atomic
    def record(actor, appointment_id, version=None, **fields):
        """Create the notes, or edit them while keeping the previous version. Omitted fields stay as they are."""
        appointment = AppointmentService._lock_for_update(appointment_id)
        if not actor.is_superuser and actor.role == User.DOCTOR and appointment.doctor.user_id != actor.id:
            raise Http404('Appointment not found.')
        if appointment.status not in (Appointment.IN_CONSULTATION, Appointment.COMPLETED):
            raise ConflictError(
                'Consultation notes can only be recorded during or after the consultation.',
                code='invalid_status',
                current_status=appointment.status,
            )
        branch_id = appointment.doctor.branch_id
        consultation = Consultation.objects.select_for_update().filter(appointment=appointment).first()
        if consultation is None:
            consultation = Consultation.objects.create(appointment=appointment, recorded_by=actor, **fields)
            AuditService.record(actor, 'consultation.recorded', consultation, branch_id=branch_id)
            return consultation, True
        consultation.appointment = appointment  # already loaded; the audit label needs it

        if version is not None and version != consultation.version:
            raise ConflictError(
                'These notes were changed since you opened them. Please reload and try again.',
                code='version_conflict',
                current_version=consultation.version,
            )
        changed = [name for name, value in fields.items() if getattr(consultation, name) != value]
        if not changed:
            return consultation, False

        ConsultationRevision.objects.create(
            consultation=consultation,
            version=consultation.version,
            diagnosis=consultation.diagnosis,
            prescription=consultation.prescription,
            advice=consultation.advice,
            follow_up_date=consultation.follow_up_date,
            recorded_by_id=consultation.recorded_by_id,
            recorded_at=consultation.updated_at,
        )
        for name in changed:
            setattr(consultation, name, fields[name])
        consultation.version += 1
        consultation.recorded_by = actor
        consultation.save()
        # Only field names go to the audit log; the clinical text stays in the revision.
        AuditService.record(
            actor,
            'consultation.updated',
            consultation,
            changes={'version': [consultation.version - 1, consultation.version], 'fields': sorted(changed)},
            branch_id=branch_id,
        )
        return consultation, False
