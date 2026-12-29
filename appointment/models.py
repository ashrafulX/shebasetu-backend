from uuid import uuid4

from django.conf import settings
from django.db import models
from django.db.models import Q

from clinic.models import Clinic, Doctor, DoctorSchedule
from patient.models import Patient

# Create your models here.


class Appointment(models.Model):
    BOOKED = 'BOOKED'
    CHECKED_IN = 'CHECKED_IN'
    IN_CONSULTATION = 'IN_CONSULTATION'
    COMPLETED = 'COMPLETED'
    CANCELLED = 'CANCELLED'
    NO_SHOW = 'NO_SHOW'
    NEEDS_RESCHEDULE = 'NEEDS_RESCHEDULE'
    STATUS_CHOICES = [
        (BOOKED, 'Booked'),
        (CHECKED_IN, 'Waiting'),
        (IN_CONSULTATION, 'With doctor'),
        (COMPLETED, 'Completed'),
        (CANCELLED, 'Cancelled'),
        (NO_SHOW, 'Missed'),
        (NEEDS_RESCHEDULE, 'Needs reschedule'),
    ]
    TRANSITIONS = {
        BOOKED: {CHECKED_IN, CANCELLED, NO_SHOW, NEEDS_RESCHEDULE},
        CHECKED_IN: {IN_CONSULTATION, CANCELLED, NO_SHOW, NEEDS_RESCHEDULE},
        IN_CONSULTATION: {COMPLETED, CHECKED_IN, NO_SHOW},
        NO_SHOW: {CHECKED_IN},
        NEEDS_RESCHEDULE: {BOOKED, CANCELLED},
        COMPLETED: set(),
        CANCELLED: set(),
    }
    HOLDS_SLOT = (BOOKED, CHECKED_IN, IN_CONSULTATION, COMPLETED, NO_SHOW)
    OPEN = (BOOKED, CHECKED_IN, IN_CONSULTATION)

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
    branch = models.ForeignKey(
        'clinic.Branch',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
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
    checked_in_at = models.DateTimeField(null=True, blank=True)
    called_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    requeued_at = models.DateTimeField(null=True, blank=True)
    missed_calls = models.PositiveSmallIntegerField(default=0)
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
                condition=Q(status__in=('BOOKED', 'CHECKED_IN', 'IN_CONSULTATION', 'COMPLETED', 'NO_SHOW')),
                name='one_patient_per_slot',
            ),
            models.UniqueConstraint(
                fields=['patient', 'doctor', 'date'],
                condition=Q(status__in=('BOOKED', 'CHECKED_IN', 'IN_CONSULTATION')),
                name='one_active_visit_per_doctor_day',
            ),
            models.UniqueConstraint(
                fields=['patient', 'date', 'start_time'],
                condition=Q(status__in=('BOOKED', 'CHECKED_IN', 'IN_CONSULTATION')),
                name='patient_not_in_two_places',
            ),
            models.UniqueConstraint(
                fields=['schedule', 'date'],
                condition=Q(status='IN_CONSULTATION'),
                name='one_consultation_at_a_time',
            ),
        ]

    def __str__(self):
        return f'{self.doctor} {self.date} #{self.serial}'


class Consultation(models.Model):
    appointment = models.OneToOneField(
        Appointment,
        on_delete=models.PROTECT,
        related_name='consultation',
    )
    diagnosis = models.TextField()
    prescription = models.TextField(blank=True)
    advice = models.TextField(blank=True)
    follow_up_date = models.DateField(null=True, blank=True)
    version = models.PositiveIntegerField(default=1)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='+',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f'Consultation for {self.appointment}'


class ConsultationRevision(models.Model):
    """What a consultation said before it was edited. Never updated."""

    consultation = models.ForeignKey(
        Consultation,
        on_delete=models.PROTECT,
        related_name='revisions',
    )
    version = models.PositiveIntegerField()
    diagnosis = models.TextField()
    prescription = models.TextField(blank=True)
    advice = models.TextField(blank=True)
    follow_up_date = models.DateField(null=True, blank=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='+',
    )
    recorded_at = models.DateTimeField()

    class Meta:
        ordering = ['-version']
        constraints = [
            models.UniqueConstraint(fields=['consultation', 'version'], name='consultation_revision_once'),
        ]

    def __str__(self):
        return f'{self.consultation} v{self.version}'
