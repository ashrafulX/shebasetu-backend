from datetime import datetime, timedelta

from django.db import IntegrityError, transaction
from django.utils import timezone

from api.exceptions import BusinessRuleError, ConflictError
from clinic.models import Doctor, DoctorSchedule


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
    def slots(schedule, target_date, taken=None):
        if taken is None:
            from appointment.models import Appointment
            taken = set(
                Appointment.objects.filter(
                    schedule=schedule,
                    date=target_date,
                    status__in=Appointment.HOLDS_SLOT,
                ).values_list('start_time', flat=True)
            )
        now = timezone.localtime()
        result = []
        for serial, start in SlotService.grid(schedule):
            if start in taken:
                state = 'taken'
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
        if schedules:
            rows = Appointment.objects.filter(
                schedule_id__in=[s.id for s in schedules],
                date=target_date,
                status__in=Appointment.HOLDS_SLOT,
            ).values_list('schedule_id', 'start_time')
            for sched_id, start in rows:
                taken_by_schedule.setdefault(sched_id, set()).add(start)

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
    def create_schedule(**data):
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
        return schedule

    @staticmethod
    @transaction.atomic
    def update_schedule(schedule, **data):
        doctor = lock_doctor(data.get('doctor', schedule.doctor).pk)
        weekday = data.get('weekday', schedule.weekday)
        start_time = data.get('start_time', schedule.start_time)
        end_time = data.get('end_time', schedule.end_time)
        is_active = data.get('is_active', schedule.is_active)

        if is_active:
            ScheduleService._ensure_no_overlap(
                doctor, weekday, start_time, end_time, exclude_id=schedule.pk,
            )

        for field, value in data.items():
            setattr(schedule, field, value)
        try:
            with transaction.atomic():
                schedule.save()
        except IntegrityError:
            raise ConflictError('Schedule could not be updated due to a conflict.', code='schedule_conflict')
        schedule.doctor = doctor
        return schedule
