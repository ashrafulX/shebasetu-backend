from uuid import uuid4

from django.conf import settings
from django.db import models
from django.db.models import Q

from clinic.models import Clinic, Doctor, DoctorSchedule
from patient.models import Patient

# Create your models here.


class Appointment(models.Model):
    BOOKED = 'BOOKED'
    COMPLETED = 'COMPLETED'
    CANCELLED = 'CANCELLED'
    STATUS_CHOICES = [
        (BOOKED, 'Booked'),
        (COMPLETED, 'Completed'),
        (CANCELLED, 'Cancelled'),
    ]
    HOLDS_SLOT = (BOOKED, COMPLETED)

    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    patient = models.ForeignKey(
        Patient,
        on_delete=models.PROTECT,
        related_name='appointments',
    )
    doctor = models.ForeignKey(
        Doctor,
        on_delete=models.PROTECT,
        related_name='appointments',
    )
    clinic = models.ForeignKey(
        Clinic,
        on_delete=models.PROTECT,
        related_name='appointments',
    )
    schedule = models.ForeignKey(
        DoctorSchedule,
        on_delete=models.PROTECT,
        related_name='appointments',
    )
    date = models.DateField()
    start_time = models.TimeField()
    serial = models.PositiveSmallIntegerField()
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=BOOKED)
    reason = models.CharField(max_length=300, blank=True)
    cancel_reason = models.CharField(max_length=300, blank=True)
    booked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='booked_appointments',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-date', 'start_time']
        indexes = [
            models.Index(fields=['schedule', 'date', 'serial']),
            models.Index(fields=['doctor', 'date', 'status']),
            models.Index(fields=['patient', '-date']),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=['doctor', 'date', 'start_time'],
                condition=Q(status__in=('BOOKED', 'COMPLETED')),
                name='one_patient_per_slot',
            ),
            models.UniqueConstraint(
                fields=['patient', 'doctor', 'date'],
                condition=Q(status='BOOKED'),
                name='one_active_visit_per_doctor_day',
            ),
            models.UniqueConstraint(
                fields=['patient', 'date', 'start_time'],
                condition=Q(status='BOOKED'),
                name='patient_not_in_two_places',
            ),
        ]

    def __str__(self):
        return f'{self.doctor} {self.date} #{self.serial}'
