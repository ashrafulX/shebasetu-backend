from django.conf import settings
from django.db import models

# Create your models here.


class AuditLog(models.Model):
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='+',
    )
    actor_label = models.CharField(max_length=200, default='System')
    actor_role = models.CharField(max_length=20, blank=True)
    action = models.CharField(max_length=60, db_index=True)
    object_type = models.CharField(max_length=40)
    object_id = models.CharField(max_length=64)
    object_label = models.CharField(max_length=200, blank=True)
    branch = models.ForeignKey(
        'clinic.Branch',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='+',
    )
    changes = models.JSONField(default=dict)
    reason = models.TextField(blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    request_id = models.CharField(max_length=20, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-id']
        indexes = [
            models.Index(fields=['object_type', 'object_id']),
            models.Index(fields=['actor', '-created_at']),
        ]

    def __str__(self):
        return f'{self.actor_label} {self.action} {self.object_label}'

    def save(self, *args, **kwargs):
        if self.pk is not None and not kwargs.get('force_insert', False):
            raise ValueError('AuditLog entries are append-only and cannot be modified.')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError('AuditLog entries are append-only and cannot be deleted.')
