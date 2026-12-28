from decimal import Decimal

from rest_framework import serializers

from billing.models import Invoice, InvoiceItem, Transaction


class InvoiceItemSerializer(serializers.ModelSerializer):
    class Meta:
        model = InvoiceItem
        fields = ['id', 'description', 'amount', 'is_cancelled']


class TransactionSerializer(serializers.ModelSerializer):
    invoice_number = serializers.CharField(source='invoice.number', read_only=True)
    patient_name = serializers.CharField(source='invoice.patient.full_name', read_only=True)
    branch_name = serializers.CharField(source='branch.name', default=None, read_only=True)
    created_by_name = serializers.CharField(source='created_by.get_full_name', read_only=True)

    class Meta:
        model = Transaction
        fields = [
            'id', 'invoice', 'invoice_number', 'patient_name', 'branch', 'branch_name',
            'type', 'amount', 'method', 'reference', 'reason',
            'created_by_name', 'created_at',
        ]


class InvoiceSerializer(serializers.ModelSerializer):
    patient_name = serializers.CharField(source='patient.full_name', read_only=True)
    patient_mrn = serializers.CharField(source='patient.mrn', read_only=True)
    branch_name = serializers.CharField(source='branch.name', default=None, read_only=True)
    kind = serializers.SerializerMethodField()
    status = serializers.CharField(read_only=True)
    due = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)
    net_paid = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)
    refundable = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)
    items = InvoiceItemSerializer(many=True, read_only=True)
    transactions = TransactionSerializer(many=True, read_only=True)

    class Meta:
        model = Invoice
        fields = [
            'id', 'number', 'kind', 'patient', 'patient_name', 'patient_mrn',
            'branch', 'branch_name', 'subtotal', 'discount', 'discount_reason',
            'total', 'paid', 'refunded', 'net_paid', 'due', 'refundable',
            'status', 'is_void', 'created_at', 'items', 'transactions',
        ]

    def get_kind(self, invoice):
        return 'Consultation' if invoice.appointment_id else 'Diagnostics'


class PaymentSerializer(serializers.Serializer):
    amount = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=Decimal('0.01'))
    method = serializers.ChoiceField(choices=Transaction.METHOD_CHOICES)
    reference = serializers.CharField(max_length=60, required=False, allow_blank=True, default='')


class RefundSerializer(serializers.Serializer):
    amount = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=Decimal('0.01'))
    method = serializers.ChoiceField(choices=Transaction.METHOD_CHOICES)
    reason = serializers.CharField(max_length=200)


class DiscountSerializer(serializers.Serializer):
    amount = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=Decimal('0.00'))
    reason = serializers.CharField(max_length=200)


class ReportQuerySerializer(serializers.Serializer):
    start_date = serializers.DateField(required=False)
    end_date = serializers.DateField(required=False)
    branch = serializers.IntegerField(required=False)
