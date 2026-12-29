from datetime import datetime, timedelta

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import F, Q
from django.utils import timezone

# Create your models here.

STRANDED = 'Patients still have upcoming appointments here. Record a leave or reschedule them first.'


def has_upcoming(appointments):
    """Whether patients still expect to be seen; such records must not change behind their back."""
    return appointments.filter(
        date__gte=timezone.localdate(), status__in=('BOOKED', 'CHECKED_IN', 'IN_CONSULTATION'),
    ).exists()


class Clinic(models.Model):
    name = models.CharField(max_length=120, unique=True)
    code = models.CharField(max_length=16, unique=True)
    address = models.TextField()
    phone = models.CharField(max_length=15)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name

    def clean(self):
        super().clean()
        if self.pk and not self.is_active and has_upcoming(self.appointments):
            raise ValidationError({'is_active': STRANDED})


class Branch(models.Model):
    clinic = models.ForeignKey(
        Clinic,
        on_delete=models.PROTECT,
        related_name='branches',
    )
    name = models.CharField(max_length=100)
    code = models.CharField(max_length=16, unique=True)
    address = models.TextField()
    phone = models.CharField(max_length=15)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['name']
        verbose_name_plural = 'branches'
        constraints = [
            models.UniqueConstraint(fields=['clinic', 'name'], name='unique_branch_per_clinic'),
        ]

    def __str__(self):
        return f'{self.name} ({self.clinic.name})'

    def clean(self):
        super().clean()
        if self.pk and self.doctors.exclude(clinic_id=self.clinic_id).exists():
            raise ValidationError({'clinic': 'This branch has doctors, so it cannot move to another clinic.'})
        if self.pk and not self.is_active and has_upcoming(self.appointments):
            raise ValidationError({'is_active': STRANDED})


class Doctor(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='doctor',
    )
    clinic = models.ForeignKey(
        Clinic,
        on_delete=models.PROTECT,
        related_name='doctors',
    )
    branch = models.ForeignKey(
        Branch,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='doctors',
    )
    specialty = models.CharField(max_length=100, db_index=True)
    qualification = models.CharField(max_length=200)
    consultation_fee = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(0)],
    )
    bio = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['user__first_name', 'id']

    def __str__(self):
        return self.name

    @property
    def name(self):
        full_name = self.user.get_full_name().strip()
        return f'Dr. {full_name or self.user.email}'

    def clean(self):
        super().clean()
        if self.branch_id and self.branch.clinic_id != self.clinic_id:
            raise ValidationError({'branch': 'This branch does not belong to the selected clinic.'})
        if not self.pk:
            return
        if not self.is_active and has_upcoming(self.appointments):
            raise ValidationError({'is_active': STRANDED})
        if self.would_strand_patients(self.branch_id):
            raise ValidationError({'branch': STRANDED})

    def would_strand_patients(self, new_branch_id):
        """Moving to another branch would send booked patients to the wrong place."""
        current = Doctor.objects.filter(pk=self.pk).values_list('branch_id', flat=True).first()
        return current is not None and current != new_branch_id and has_upcoming(self.appointments)


class DoctorSchedule(models.Model):
    WEEKDAYS = [
        (0, 'Monday'),
        (1, 'Tuesday'),
        (2, 'Wednesday'),
        (3, 'Thursday'),
        (4, 'Friday'),
        (5, 'Saturday'),
        (6, 'Sunday'),
    ]

    doctor = models.ForeignKey(
        Doctor,
        on_delete=models.PROTECT,
        related_name='schedules',
    )
    weekday = models.PositiveSmallIntegerField(choices=WEEKDAYS)
    start_time = models.TimeField()
    end_time = models.TimeField()
    slot_minutes = models.PositiveSmallIntegerField(
        default=15,
        validators=[MinValueValidator(5), MaxValueValidator(120)],
    )
    room = models.CharField(max_length=20, blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['weekday', 'start_time']
        indexes = [
            models.Index(fields=['doctor', 'weekday', 'is_active']),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(end_time__gt=F('start_time')),
                name='schedule_ends_after_start',
            ),
        ]

    def __str__(self):
        return f'{self.doctor} {self.get_weekday_display()} {self.start_time:%H:%M}-{self.end_time:%H:%M}'


class DoctorLeave(models.Model):
    doctor = models.ForeignKey(
        Doctor,
        on_delete=models.PROTECT,
        related_name='leaves',
    )
    start_date = models.DateField()
    end_date = models.DateField()
    start_time = models.TimeField(null=True, blank=True)
    end_time = models.TimeField(null=True, blank=True)
    reason = models.CharField(max_length=250)
    is_emergency = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='+',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-start_date', '-id']
        indexes = [
            models.Index(fields=['doctor', 'is_active', 'start_date', 'end_date']),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(end_date__gte=F('start_date')),
                name='leave_dates_in_order',
            ),
            models.CheckConstraint(
                condition=Q(start_time__isnull=True, end_time__isnull=True) | Q(end_time__gt=F('start_time')),
                name='leave_times_in_order',
            ),
        ]

    def __str__(self):
        return f'{self.doctor} unavailable {self.start_date} to {self.end_date}'

    def covers(self, target_date, start, minutes=0):
        """Whether a slot of this length starting then overlaps the leave."""
        if not (self.start_date <= target_date <= self.end_date):
            return False
        if self.start_time is None:
            return True
        slot_end = datetime.combine(target_date, start) + timedelta(minutes=minutes)
        return start < self.end_time and (
            start >= self.start_time or slot_end > datetime.combine(target_date, self.start_time)
        )
