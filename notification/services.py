import logging
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.utils.module_loading import import_string

from notification.models import Notification, OutboxMessage
from patient.models import Patient

logger = logging.getLogger(__name__)

RETRY_MINUTES = (1, 5, 15, 60)


class NotificationService:
    @staticmethod
    def notify(patient_id, title, body, kind=Notification.INFO, key=None):
        defaults = {
            'patient_id': patient_id,
            'title': title[:120],
            'body': body,
            'kind': kind,
        }
        if key:
            notification, created = Notification.objects.get_or_create(key=key, defaults=defaults)
            if not created:
                return notification
        else:
            notification = Notification.objects.create(**defaults)

        patient_info = (
            Patient.objects.filter(pk=patient_id)
            .values('phone', 'registered_branch_id')
            .first()
        )
        if patient_info and patient_info['phone']:
            message = OutboxMessage.objects.create(
                notification=notification,
                to=patient_info['phone'],
                branch_id=patient_info['registered_branch_id'],
            )
            transaction.on_commit(
                lambda msg_id=message.pk: NotificationService.deliver(msg_id),
                robust=True,
            )
        return notification

    @staticmethod
    def notify_many(items):
        if not items:
            return []
        records = [
            Notification(
                patient_id=item['patient_id'],
                title=item['title'][:120],
                body=item['body'],
                kind=item.get('kind', Notification.INFO),
                key=item.get('key'),
            )
            for item in items
        ]
        created = Notification.objects.bulk_create(records)

        patient_ids = {n.patient_id for n in created}
        contact_map = {
            pid: (phone, branch_id)
            for pid, phone, branch_id in Patient.objects.filter(pk__in=patient_ids).values_list(
                'id', 'phone', 'registered_branch_id',
            )
        }
        outbox_rows = []
        for notif in created:
            phone, branch_id = contact_map.get(notif.patient_id, ('', None))
            if phone:
                outbox_rows.append(
                    OutboxMessage(
                        notification=notif,
                        to=phone,
                        branch_id=branch_id,
                    )
                )
        if outbox_rows:
            messages = OutboxMessage.objects.bulk_create(outbox_rows)
            msg_ids = [m.pk for m in messages]
            transaction.on_commit(
                lambda ids=msg_ids: NotificationService.deliver_many(ids),
                robust=True,
            )
        return created

    @staticmethod
    def notify_users(users, title, body, kind=Notification.INFO):
        """In-app only: employees do not get SMS."""
        return Notification.objects.bulk_create([
            Notification(user=user, title=title[:120], body=body, kind=kind) for user in users
        ])

    @staticmethod
    def deliver(message_id):
        return NotificationService.deliver_many([message_id]) == 1

    @staticmethod
    @transaction.atomic
    def deliver_many(message_ids):
        """Sends the pending messages and returns how many went out. Two queries, however many messages."""
        messages = list(
            OutboxMessage.objects.select_for_update(skip_locked=True, of=('self',))
            .select_related('notification')
            .filter(pk__in=message_ids, status=OutboxMessage.PENDING)
            .order_by('pk')
        )
        if not messages:
            return 0
        for message in messages:
            NotificationService._send(message)
        OutboxMessage.objects.bulk_update(
            messages, ['status', 'attempts', 'next_attempt_at', 'last_error', 'sent_at'],
        )
        return sum(message.status == OutboxMessage.SENT for message in messages)

    @staticmethod
    def _send(message):
        message.attempts += 1
        try:
            provider_cls = import_string(settings.SMS_PROVIDER)
            provider_cls().send(
                message.to,
                f'{message.notification.title}. {message.notification.body}',
                message.pk,
            )
        except Exception as err:
            message.last_error = str(err)[:200]
            if message.attempts > len(RETRY_MINUTES):
                message.status = OutboxMessage.FAILED
                logger.error('Outbox message %s failed permanently after %s attempts', message.pk, message.attempts)
            else:
                delay = RETRY_MINUTES[message.attempts - 1]
                message.next_attempt_at = timezone.now() + timedelta(minutes=delay)
        else:
            message.status = OutboxMessage.SENT
            message.sent_at = timezone.now()
            message.last_error = ''

    @staticmethod
    def deliver_due(limit=100):
        due_ids = list(
            OutboxMessage.objects.filter(
                status=OutboxMessage.PENDING,
                next_attempt_at__lte=timezone.now(),
            )
            .order_by('next_attempt_at')
            .values_list('pk', flat=True)[:limit]
        )
        return NotificationService.deliver_many(due_ids)
