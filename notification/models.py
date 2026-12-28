from django.db import models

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
    read_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at', '-id']
        indexes = [
            models.Index(fields=['patient', 'read_at']),
        ]

    def __str__(self):
        return f'{self.patient}: {self.title}'
