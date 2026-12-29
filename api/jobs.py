import logging
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from appointment.models import Appointment
from appointment.services import AppointmentService
from audit.models import AuditLog
from audit.services import AuditService
from billing.services import BillingService
from diagnostic.models import TestOrderItem
from notification.models import Notification
from notification.services import NotificationService
from users.models import User

logger = logging.getLogger(__name__)


def send_appointment_reminders():
    tomorrow = timezone.localdate() + timedelta(days=1)
    appointments = list(
        Appointment.objects.filter(date=tomorrow, status=Appointment.BOOKED)
        .select_related('patient', 'doctor__user', 'branch', 'clinic')
    )
    if not appointments:
        return 0
    keys = [f'reminder:{appt.pk}:{tomorrow}' for appt in appointments]
    existing_keys = set(Notification.objects.filter(key__in=keys).values_list('key', flat=True))

    sent = 0
    for appt, key in zip(appointments, keys):
        if key in existing_keys:
            continue
        place = appt.branch.name if appt.branch else appt.clinic.name
        NotificationService.notify(
            patient_id=appt.patient_id,
            title='Appointment Tomorrow',
            body=(
                f'Reminder: you have an appointment with {appt.doctor.name} tomorrow '
                f'({appt.date:%d %b %Y} at {appt.start_time:%I:%M %p}, Serial #{appt.serial}) at {place}.'
            ),
            kind=Notification.INFO,
            key=key,
        )
        sent += 1
    return sent


def close_past_appointments():
    today = timezone.localdate()
    closed = 0

    past_booked_ids = list(
        Appointment.objects.filter(date__lt=today, status=Appointment.BOOKED).values_list('pk', flat=True)
    )
    for appt_id in past_booked_ids:
        with transaction.atomic():
            locked = AppointmentService._lock_for_update(appt_id)
            if locked.status != Appointment.BOOKED:
                continue
            AppointmentService._move(locked, Appointment.NO_SHOW, cancel_reason='Did not arrive')
            AuditService.record(
                None,
                'appointment.no_show',
                locked,
                changes={'status': [Appointment.BOOKED, Appointment.NO_SHOW]},
                reason='Past appointment closed automatically',
                branch_id=locked.branch_id or locked.doctor.branch_id,
            )
            closed += 1

    past_waiting_ids = list(
        Appointment.objects.filter(date__lt=today, status=Appointment.CHECKED_IN).values_list('pk', flat=True)
    )
    for appt_id in past_waiting_ids:
        with transaction.atomic():
            locked = AppointmentService._lock_for_update(appt_id)
            if locked.status != Appointment.CHECKED_IN:
                continue
            AppointmentService._move(locked, Appointment.NEEDS_RESCHEDULE, cancel_reason='Session ended')
            NotificationService.notify(
                patient_id=locked.patient_id,
                title='Appointment Needs Rescheduling',
                body=(
                    f'Your session with {locked.doctor.name} on {locked.date:%d %b %Y} ended '
                    f'before your turn. Please reschedule for another available slot.'
                ),
                kind=Notification.URGENT,
                key=f'session-ended:{locked.pk}',
            )
            AuditService.record(
                None,
                'appointment.needs_reschedule',
                locked,
                changes={'status': [Appointment.CHECKED_IN, Appointment.NEEDS_RESCHEDULE]},
                reason='Session ended before consultation',
                branch_id=locked.branch_id or locked.doctor.branch_id,
            )
            closed += 1

    # The patient was called in, but nobody pressed "complete": finish and bill the visit.
    open_ids = list(
        Appointment.objects.filter(date__lt=today, status=Appointment.IN_CONSULTATION).values_list('pk', flat=True)
    )
    for appt_id in open_ids:
        with transaction.atomic():
            locked = AppointmentService._lock_for_update(appt_id)
            if locked.status != Appointment.IN_CONSULTATION:
                continue
            slot = timedelta(minutes=locked.schedule.slot_minutes)
            AppointmentService._move(
                locked, Appointment.COMPLETED, completed_at=(locked.called_at or timezone.now()) + slot,
            )
            BillingService.bill_appointment(locked)
            AuditService.record(
                None,
                'appointment.completed',
                locked,
                changes={'status': [Appointment.IN_CONSULTATION, Appointment.COMPLETED]},
                reason='Doctor did not mark the visit complete; closed automatically',
                branch_id=locked.branch_id or locked.doctor.branch_id,
            )
            closed += 1
    return closed


def _overdue_recipients(item, employees):
    """Whoever can move the sample forward now; admins when that branch has nobody."""
    if item.status == TestOrderItem.IN_REVIEW:
        role = User.PATHOLOGIST
    else:
        role = User.LAB_TECH
        assigned = [e for e in employees if e.pk == item.assigned_to_id]
        if assigned:
            return assigned
    team = [e for e in employees if e.role == role and e.branch_id in (None, item.order.branch_id)]
    return team or [e for e in employees if e.role == User.ADMIN]


def escalate_overdue_samples():
    now = timezone.now()
    today = timezone.localdate()
    overdue_items = list(
        TestOrderItem.objects.filter(
            status__in=TestOrderItem.OVERDUE_STATUSES,
            due_at__lt=now,
        ).select_related('order', 'test')
    )
    if not overdue_items:
        return 0
    item_ids = [str(item.pk) for item in overdue_items]
    already_logged = set(
        AuditLog.objects.filter(
            action='sample.overdue_escalated',
            object_id__in=item_ids,
            created_at__date=today,
        ).values_list('object_id', flat=True)
    )
    employees = list(
        User.objects.filter(is_active=True, role__in=(User.LAB_TECH, User.PATHOLOGIST, User.ADMIN))
    )
    escalated = 0
    for item in overdue_items:
        if str(item.pk) in already_logged:
            continue
        with transaction.atomic():
            NotificationService.notify_users(
                _overdue_recipients(item, employees),
                title='Sample Overdue',
                body=(
                    f'{item.test.name} sample {item.sample_code} was due '
                    f'{timezone.localtime(item.due_at):%d %b %Y %I:%M %p} and is still '
                    f'"{item.get_status_display()}".'
                ),
                kind=Notification.URGENT,
            )
            AuditService.record(
                None,
                'sample.overdue_escalated',
                item,
                changes={'sample_code': item.sample_code, 'due_at': item.due_at.isoformat()},
                reason=f'{item.test.name} sample passed turnaround SLA',
                branch_id=item.order.branch_id,
            )
        escalated += 1
    return escalated


def run_all_jobs():
    jobs = [
        ('messages', NotificationService.deliver_due),
        ('reminders', send_appointment_reminders),
        ('closed_visits', close_past_appointments),
        ('overdue_escalations', escalate_overdue_samples),
    ]
    result = {}
    for name, fn in jobs:
        try:
            result[name] = fn()
        except Exception:
            logger.exception('Scheduled job %s failed', name)
            result[name] = 'failed'
    return result
