from django.contrib.auth.models import AbstractUser
from django.core.exceptions import ValidationError
from django.db import models

from clinic.models import STRANDED, has_upcoming
from users.managers import CustomUserManager

# Create your models here.


class User(AbstractUser):
    PATIENT = 'PATIENT'
    DOCTOR = 'DOCTOR'
    STAFF = 'STAFF'
    LAB_TECH = 'LAB_TECH'
    PATHOLOGIST = 'PATHOLOGIST'
    ACCOUNTANT = 'ACCOUNTANT'
    ADMIN = 'ADMIN'
    ROLE_CHOICES = [
        (PATIENT, 'Patient'),
        (DOCTOR, 'Doctor'),
        (STAFF, 'Staff'),
        (LAB_TECH, 'Lab Technician'),
        (PATHOLOGIST, 'Pathologist'),
        (ACCOUNTANT, 'Accountant'),
        (ADMIN, 'Admin'),
    ]

    username = None
    email = models.EmailField(unique=True)
    address = models.TextField(blank=True, null=True)
    phone_number = models.CharField(max_length=15, blank=True, null=True)
    role = models.CharField(max_length=20, choices=ROLE_CHOICES, default=PATIENT, db_index=True)
    branch = models.ForeignKey(
        'clinic.Branch',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='staff_users',
    )

    USERNAME_FIELD = 'email'
    REQUIRED_FIELDS = []

    objects = CustomUserManager()

    def clean(self):
        super().clean()
        doctor = getattr(self, 'doctor', None) if self.pk else None
        if doctor and has_upcoming(doctor.appointments):
            if not self.is_active:
                raise ValidationError({'is_active': STRANDED})
            if self.role != User.DOCTOR:
                raise ValidationError({'role': STRANDED})

    def save(self, *args, **kwargs):
        self.email = (self.email or '').strip().lower()
        super().save(*args, **kwargs)

    def __str__(self):
        return f"First name: {self.first_name}, Email: {self.email}"
