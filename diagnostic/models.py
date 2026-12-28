from uuid import uuid4

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import Q

# Create your models here.


class Test(models.Model):
    code = models.CharField(max_length=16, unique=True)
    name = models.CharField(max_length=120)
    category = models.CharField(max_length=60, db_index=True)
    sample_type = models.CharField(max_length=40)
    price = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(0)])
    turnaround_hours = models.PositiveSmallIntegerField(default=24)
    parameters = models.JSONField(default=list)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['category', 'name']

    def __str__(self):
        return self.name


class TestOrder(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    patient = models.ForeignKey(
        'patient.Patient',
        on_delete=models.PROTECT,
        related_name='test_orders',
    )
    branch = models.ForeignKey(
        'clinic.Branch',
        on_delete=models.PROTECT,
        related_name='test_orders',
    )
    appointment = models.ForeignKey(
        'appointment.Appointment',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='test_orders',
    )
    referred_by = models.ForeignKey(
        'clinic.Doctor',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='test_orders',
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='+',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['patient', '-created_at']),
            models.Index(fields=['branch', '-created_at']),
        ]

    def __str__(self):
        return f'Tests for {self.patient} at {self.branch.name}'


class TestOrderItem(models.Model):
    ORDERED = 'ORDERED'
    COLLECTED = 'COLLECTED'
    IN_PROGRESS = 'IN_PROGRESS'
    READY = 'READY'
    DELIVERED = 'DELIVERED'
    CANCELLED = 'CANCELLED'
    STATUS_CHOICES = [
        (ORDERED, 'Waiting for sample'),
        (COLLECTED, 'Sample collected'),
        (IN_PROGRESS, 'In lab'),
        (READY, 'Report ready for collection'),
        (DELIVERED, 'Delivered'),
        (CANCELLED, 'Cancelled'),
    ]
    TRANSITIONS = {
        ORDERED: {COLLECTED, CANCELLED},
        COLLECTED: {IN_PROGRESS, ORDERED},
        IN_PROGRESS: {READY, ORDERED},
        READY: {DELIVERED, IN_PROGRESS},
        DELIVERED: set(),
        CANCELLED: set(),
    }

    order = models.ForeignKey(
        TestOrder,
        on_delete=models.PROTECT,
        related_name='items',
    )
    test = models.ForeignKey(
        Test,
        on_delete=models.PROTECT,
        related_name='order_items',
    )
    price = models.DecimalField(max_digits=10, decimal_places=2)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=ORDERED, db_index=True)
    sample_code = models.CharField(max_length=32, unique=True, null=True, blank=True)
    collected_at = models.DateTimeField(null=True, blank=True)
    due_at = models.DateTimeField(null=True, blank=True)
    delivered_at = models.DateTimeField(null=True, blank=True)
    note = models.CharField(max_length=300, blank=True)
    version = models.PositiveIntegerField(default=1)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['id']
        constraints = [
            models.UniqueConstraint(fields=['order', 'test'], name='test_once_per_order'),
        ]

    def __str__(self):
        return f'{self.test.name} for {self.order.patient}'


class Report(models.Model):
    READY = 'READY'
    SUPERSEDED = 'SUPERSEDED'
    STATUS_CHOICES = [
        (READY, 'Ready'),
        (SUPERSEDED, 'Superseded'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    item = models.ForeignKey(
        TestOrderItem,
        on_delete=models.PROTECT,
        related_name='reports',
    )
    version_no = models.PositiveSmallIntegerField(default=1)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=READY)
    results = models.JSONField()
    remarks = models.TextField(blank=True)
    prepared_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='+',
    )
    released_at = models.DateTimeField(auto_now_add=True)
    first_viewed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-released_at', '-version_no']
        constraints = [
            models.UniqueConstraint(fields=['item', 'version_no'], name='report_version_once'),
            models.UniqueConstraint(
                fields=['item'],
                condition=Q(status='READY'),
                name='one_live_report_per_item',
            ),
        ]

    def __str__(self):
        return f'{self.item.test.name} report v{self.version_no}'
