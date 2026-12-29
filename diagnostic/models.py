from uuid import uuid4

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import F, Q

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
    IN_REVIEW = 'IN_REVIEW'
    READY = 'READY'
    DELIVERED = 'DELIVERED'
    CANCELLED = 'CANCELLED'
    STATUS_CHOICES = [
        (ORDERED, 'Waiting for sample'),
        (COLLECTED, 'Sample collected'),
        (IN_PROGRESS, 'In lab'),
        (IN_REVIEW, 'Waiting for approval'),
        (READY, 'Report ready for collection'),
        (DELIVERED, 'Delivered'),
        (CANCELLED, 'Cancelled'),
    ]
    TRANSITIONS = {
        ORDERED: {COLLECTED, CANCELLED},
        COLLECTED: {IN_PROGRESS, ORDERED},
        IN_PROGRESS: {IN_REVIEW, ORDERED},
        IN_REVIEW: {READY, IN_PROGRESS},
        READY: {DELIVERED, IN_PROGRESS},
        DELIVERED: {IN_PROGRESS},
        CANCELLED: set(),
    }
    PENDING_STATUSES = (ORDERED, COLLECTED, IN_PROGRESS, IN_REVIEW)
    OVERDUE_STATUSES = (COLLECTED, IN_PROGRESS, IN_REVIEW)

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
    assigned_to = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='assigned_lab_items',
    )
    note = models.CharField(max_length=300, blank=True)
    version = models.PositiveIntegerField(default=1)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['id']
        indexes = [
            models.Index(fields=['status', 'due_at']),
        ]
        constraints = [
            models.UniqueConstraint(fields=['order', 'test'], name='test_once_per_order'),
        ]

    def __str__(self):
        return f'{self.test.name} for {self.order.patient}'


class SampleLog(models.Model):
    item = models.ForeignKey(
        TestOrderItem,
        on_delete=models.CASCADE,
        related_name='logs',
    )
    from_status = models.CharField(max_length=20, blank=True)
    to_status = models.CharField(max_length=20)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='+',
    )
    note = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['created_at', 'id']
        indexes = [
            models.Index(fields=['item', 'created_at']),
        ]

    def __str__(self):
        return f'{self.item_id}: {self.from_status} -> {self.to_status}'


class Report(models.Model):
    SUBMITTED = 'SUBMITTED'
    RETURNED = 'RETURNED'
    READY = 'READY'
    SUPERSEDED = 'SUPERSEDED'
    STATUS_CHOICES = [
        (SUBMITTED, 'Submitted for review'),
        (RETURNED, 'Returned for revision'),
        (READY, 'Approved and ready'),
        (SUPERSEDED, 'Superseded'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid4, editable=False)
    item = models.ForeignKey(
        TestOrderItem,
        on_delete=models.PROTECT,
        related_name='reports',
    )
    version_no = models.PositiveSmallIntegerField(default=1)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=SUBMITTED)
    results = models.JSONField()
    remarks = models.TextField(blank=True)
    prepared_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='+',
    )
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='+',
    )
    review_note = models.CharField(max_length=300, blank=True)
    approved_at = models.DateTimeField(null=True, blank=True)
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
            models.CheckConstraint(
                condition=Q(reviewed_by__isnull=True) | ~Q(reviewed_by=F('prepared_by')),
                name='report_reviewed_by_someone_else',
            ),
        ]

    def __str__(self):
        return f'{self.item.test.name} report v{self.version_no}'
