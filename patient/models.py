from django.conf import settings
from django.db import models
from django.db.models.functions import Lower

# Create your models here.


class Patient(models.Model):
    GENDER_CHOICES = [
        ('F', 'Female'),
        ('M', 'Male'),
        ('O', 'Other'),
    ]
    BLOOD_GROUPS = [(g, g) for g in ('A+', 'A-', 'B+', 'B-', 'AB+', 'AB-', 'O+', 'O-')]

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='patient',
    )
    full_name = models.CharField(max_length=120)
    phone = models.CharField(max_length=15, db_index=True)
    date_of_birth = models.DateField()
    gender = models.CharField(max_length=1, choices=GENDER_CHOICES)
    blood_group = models.CharField(max_length=3, choices=BLOOD_GROUPS, blank=True)
    allergies = models.CharField(max_length=300, blank=True)
    address = models.CharField(max_length=200, blank=True)
    registered_branch = models.ForeignKey(
        'clinic.Branch',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='registered_patients',
    )
    version = models.PositiveIntegerField(default=1)
    claim_code_hash = models.CharField(max_length=128, blank=True)
    claim_code_expires = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-id']
        constraints = [
            models.UniqueConstraint(
                Lower('full_name'),
                'phone',
                'date_of_birth',
                name='patient_unique_identity',
            ),
        ]

    def __str__(self):
        return f'{self.full_name} ({self.mrn})'

    @property
    def mrn(self):
        return f'SS-{self.pk:06d}'
