from datetime import datetime, timedelta

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, transaction
from django.http import Http404
from django.utils import timezone

from api.exceptions import BusinessRuleError, ConflictError
from appointment.models import Appointment
from clinic.models import DoctorSchedule
from clinic.services import SlotService, lock_doctor

BOOKING_HORIZON_DAYS = 30


class AppointmentService:
    @staticmethod
    def _explain_integrity_error(error):
        text = str(error)
        if 'one_active_visit_per_doctor_day' in text or (
            'patient_id' in text and 'doctor_id' in text and 'date' in text
        ):
            return ConflictError(
                'You already have an active appointment with this doctor on this date.',
                code='already_booked',
            )
        if 'patient_not_in_two_places' in text or (
            'patient_id' in text and 'date' in text and 'start_time' in text
        ):
            return ConflictError(
                'You already have another appointment at this exact date and time.',
                code='already_booked',
            )
        return ConflictError(
            'This slot was just booked by someone else. Please choose another time.',
            code='slot_unavailable',
        )

    @staticmethod
    def _claim_slot(schedule_id, target_date, start_time):
        doctor_id = (
            DoctorSchedule.objects.filter(pk=schedule_id)
            .values_list('doctor_id', flat=True)
            .first()
        )
        if doctor_id is None:
            raise BusinessRuleError('This schedule does not exist.', code='schedule_not_found')

        doctor = lock_doctor(doctor_id)
        try:
            schedule = DoctorSchedule.objects.get(pk=schedule_id)
        except DoctorSchedule.DoesNotExist:
            raise BusinessRuleError('This schedule does not exist.', code='schedule_not_found')

        if not schedule.is_active or not doctor.is_active or not doctor.clinic.is_active or not doctor.user.is_active:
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
        try:
            with transaction.atomic():
                appointment = Appointment.objects.create(
                    patient=patient,
                    doctor=doctor,
                    clinic=doctor.clinic,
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
        return appointment

    @staticmethod
    @transaction.atomic
    def cancel(actor, appointment_id, reason=''):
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
            appointment = (
                Appointment.objects.select_for_update(of=('self',))
                .select_related('patient__user', 'doctor__user', 'clinic', 'schedule')
                .get(pk=appointment_id)
            )
        except Appointment.DoesNotExist:
            raise Http404('Appointment not found.')

        is_staff_or_admin = actor.is_superuser or actor.role in ('STAFF', 'ADMIN')
        if not is_staff_or_admin and appointment.patient.user_id != actor.id and appointment.doctor.user_id != actor.id:
            raise Http404('Appointment not found.')

        if appointment.status != Appointment.BOOKED:
            raise ConflictError(
                f'This appointment is already {appointment.get_status_display().lower()}.',
                code='invalid_status',
            )

        if not is_staff_or_admin:
            starts_at = timezone.make_aware(datetime.combine(appointment.date, appointment.start_time))
            if starts_at <= timezone.now():
                raise BusinessRuleError(
                    'Cannot cancel an appointment whose time has already passed.',
                    code='appointment_past',
                )

        appointment.status = Appointment.CANCELLED
        appointment.cancel_reason = reason[:300]
        appointment.save(update_fields=['status', 'cancel_reason', 'updated_at'])
        return appointment
