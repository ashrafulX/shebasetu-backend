from django.db import models
from django.utils import timezone

# Create your models here.


class Notification(models.Model):
    INFO = 'INFO'
    URGENT = 'URGENT'
    KIND_CHOICES = [
        (INFO, 'Information'),
        (URGENT, 'Urgent'),
    ]

    patient = models.ForeignKey(
        'patient.Patient',
        on_delete=models.PROTECT,
        related_name='notifications',
    )
    title = models.CharField(max_length=120)
    body = models.TextField()
    kind = models.CharField(max_length=10, choices=KIND_CHOICES, default=INFO)
    key = models.CharField(max_length=120, unique=True, null=True, blank=True)
    read_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at', '-id']
        indexes = [
            models.Index(fields=['patient', 'read_at']),
        ]

    def __str__(self):
        return f'{self.patient}: {self.title}'


class OutboxMessage(models.Model):
    PENDING = 'PENDING'
    SENT = 'SENT'
    FAILED = 'FAILED'
    STATUS_CHOICES = [
        (PENDING, 'Pending'),
        (SENT, 'Sent'),
        (FAILED, 'Failed'),
    ]

    notification = models.OneToOneField(
        Notification,
        on_delete=models.CASCADE,
        related_name='outbox',
    )
    branch = models.ForeignKey(
        'clinic.Branch',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='+',
    )
    to = models.CharField(max_length=20)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=PENDING)
    attempts = models.PositiveSmallIntegerField(default=0)
    next_attempt_at = models.DateTimeField(default=timezone.now)
    last_error = models.CharField(max_length=200, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-id']
        indexes = [
            models.Index(fields=['status', 'next_attempt_at']),
        ]

    def __str__(self):
        return f'{self.to}: {self.notification.title}'
