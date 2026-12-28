from decimal import Decimal

from django.conf import settings
from django.db import models
from django.db.models import F, Q

# Create your models here.


class Invoice(models.Model):
    patient = models.ForeignKey(
        'patient.Patient',
        on_delete=models.PROTECT,
        related_name='invoices',
    )
    branch = models.ForeignKey(
        'clinic.Branch',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='invoices',
    )
    appointment = models.OneToOneField(
        'appointment.Appointment',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='invoice',
    )
    test_order = models.OneToOneField(
        'diagnostic.TestOrder',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='invoice',
    )
    subtotal = models.DecimalField(max_digits=10, decimal_places=2)
    discount = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
    discount_reason = models.CharField(max_length=200, blank=True)
    total = models.DecimalField(max_digits=10, decimal_places=2)
    paid = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
    refunded = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
    is_void = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-id']
        indexes = [
            models.Index(fields=['branch', '-created_at']),
            models.Index(fields=['patient', '-created_at']),
        ]
        constraints = [
            models.CheckConstraint(condition=Q(total__gte=0), name='invoice_total_not_negative'),
            models.CheckConstraint(condition=Q(total=F('subtotal') - F('discount')), name='invoice_total_adds_up'),
            models.CheckConstraint(condition=Q(refunded__lte=F('paid')), name='invoice_refund_within_paid'),
            models.CheckConstraint(
                condition=(
                    Q(appointment__isnull=False, test_order__isnull=True)
                    | Q(appointment__isnull=True, test_order__isnull=False)
                ),
                name='invoice_has_one_source',
            ),
        ]

    def __str__(self):
        return self.number

    @property
    def number(self):
        return f'INV-{self.pk:06d}'

    @property
    def net_paid(self):
        return self.paid - self.refunded

    @property
    def due(self):
        return max(self.total - self.net_paid, Decimal('0.00'))

    @property
    def refundable(self):
        return max(self.net_paid - self.total, Decimal('0.00'))

    @property
    def status(self):
        if self.refundable > 0:
            return 'REFUND_DUE'
        if self.is_void:
            return 'VOID'
        if self.due == 0:
            return 'PAID'
        return 'PARTIAL' if self.net_paid > 0 else 'UNPAID'


class InvoiceItem(models.Model):
    invoice = models.ForeignKey(
        Invoice,
        on_delete=models.CASCADE,
        related_name='items',
    )
    description = models.CharField(max_length=160)
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    test_item = models.OneToOneField(
        'diagnostic.TestOrderItem',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='invoice_item',
    )
    is_cancelled = models.BooleanField(default=False)

    def __str__(self):
        return self.description


class Transaction(models.Model):
    PAYMENT = 'PAYMENT'
    REFUND = 'REFUND'
    TYPE_CHOICES = [
        (PAYMENT, 'Payment'),
        (REFUND, 'Refund'),
    ]
    METHOD_CHOICES = [
        ('CASH', 'Cash'),
        ('CARD', 'Card'),
        ('MOBILE', 'Mobile banking'),
    ]

    invoice = models.ForeignKey(
        Invoice,
        on_delete=models.PROTECT,
        related_name='transactions',
    )
    branch = models.ForeignKey(
        'clinic.Branch',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='transactions',
    )
    type = models.CharField(max_length=10, choices=TYPE_CHOICES)
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    method = models.CharField(max_length=10, choices=METHOD_CHOICES)
    reference = models.CharField(max_length=60, blank=True)
    reason = models.CharField(max_length=200, blank=True)
    idempotency_key = models.CharField(max_length=64, unique=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='+',
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-created_at', '-id']
        indexes = [
            models.Index(fields=['branch', 'type', '-created_at']),
        ]
        constraints = [
            models.CheckConstraint(condition=Q(amount__gt=0), name='transaction_amount_positive'),
        ]

    def __str__(self):
        return f'{self.get_type_display()} {self.amount} on {self.invoice}'

    def save(self, *args, **kwargs):
        if self.pk is not None and not kwargs.get('force_insert', False):
            raise ValueError('Ledger transactions are append-only and cannot be modified.')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError('Ledger transactions are append-only and cannot be deleted.')
