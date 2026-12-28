from notification.models import Notification


class NotificationService:
    @staticmethod
    def notify(patient_id, title, body, kind=Notification.INFO):
        return Notification.objects.create(
            patient_id=patient_id,
            title=title[:120],
            body=body,
            kind=kind,
        )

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
            )
            for item in items
        ]
        return Notification.objects.bulk_create(records)
