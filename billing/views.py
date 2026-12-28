import csv
import re

from django.db.models import F, Prefetch, Q, prefetch_related_objects
from django.http import HttpResponse
from django.utils import timezone
from django_filters.rest_framework import DjangoFilterBackend
from drf_yasg import openapi
from drf_yasg.utils import swagger_auto_schema
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.viewsets import ReadOnlyModelViewSet

from api.exceptions import BusinessRuleError
from api.pagination import DefaultPagination
from api.permissions import IsFinance, IsFinanceOrStaff, is_schema_view
from billing.models import Invoice, Transaction
from billing.serializers import (
    DiscountSerializer,
    InvoiceSerializer,
    PaymentSerializer,
    RefundSerializer,
    ReportQuerySerializer,
    TransactionSerializer,
)
from billing.services import BillingService
from users.models import User

# Create your views here.

idempotency_header = openapi.Parameter(
    'Idempotency-Key',
    openapi.IN_HEADER,
    type=openapi.TYPE_STRING,
    required=True,
    description='Unique key per payment/refund attempt to prevent duplicate charges.',
)


class InvoiceViewSet(ReadOnlyModelViewSet):
    serializer_class = InvoiceSerializer
    permission_classes = [IsFinanceOrStaff]
    pagination_class = DefaultPagination
    filter_backends = [DjangoFilterBackend]
    filterset_fields = ['branch', 'patient', 'is_void']

    def get_queryset(self):
        if is_schema_view(self):
            return Invoice.objects.none()
        queryset = Invoice.objects.select_related('patient', 'branch').prefetch_related(
            'items',
            Prefetch(
                'transactions',
                queryset=Transaction.objects.select_related('created_by', 'branch', 'invoice__patient'),
            ),
        )
        user = self.request.user
        if not user.is_superuser and user.role != User.ADMIN and user.branch_id:
            queryset = queryset.filter(branch_id=user.branch_id)
        inv_status = self.request.query_params.get('status', '').upper()
        if inv_status == 'PAID':
            queryset = queryset.filter(is_void=False, total=F('paid') - F('refunded'))
        elif inv_status == 'UNPAID':
            queryset = queryset.filter(is_void=False, paid=F('refunded'), total__gt=0)
        elif inv_status == 'PARTIAL':
            queryset = queryset.filter(is_void=False, paid__gt=F('refunded'), total__gt=F('paid') - F('refunded'))
        elif inv_status == 'REFUND_DUE':
            queryset = queryset.filter(total__lt=F('paid') - F('refunded'))
        elif inv_status == 'VOID':
            queryset = queryset.filter(is_void=True)

        search = self.request.query_params.get('search', '').strip()
        if search:
            match = re.fullmatch(r'INV-?0*(\d{1,9})', search, re.IGNORECASE)
            if match:
                queryset = queryset.filter(pk=int(match.group(1)))
            else:
                queryset = queryset.filter(
                    Q(patient__full_name__icontains=search) | Q(patient__phone__icontains=search)
                )
        return queryset

    def _serialize_invoice(self, invoice):
        prefetch_related_objects(
            [invoice],
            'items',
            Prefetch(
                'transactions',
                queryset=Transaction.objects.select_related('created_by', 'branch', 'invoice__patient'),
            ),
        )
        return InvoiceSerializer(invoice).data

    def _handle_money(self, serializer_class, operation, pk):
        key = self.request.headers.get('Idempotency-Key', '').strip()
        if not 8 <= len(key) <= 64:
            raise BusinessRuleError(
                'An Idempotency-Key header (8-64 chars) is required.',
                code='idempotency_key_required',
            )
        serializer = serializer_class(data=self.request.data)
        serializer.is_valid(raise_exception=True)
        _, invoice, created = operation(self.request.user, pk, key=key, **serializer.validated_data)
        return Response(
            self._serialize_invoice(invoice),
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )

    @swagger_auto_schema(
        request_body=PaymentSerializer,
        manual_parameters=[idempotency_header],
        responses={201: InvoiceSerializer, 200: 'Idempotent replay', 409: 'Overpayment'},
    )
    @action(detail=True, methods=['post'], permission_classes=[IsFinanceOrStaff])
    def pay(self, request, pk=None):
        return self._handle_money(PaymentSerializer, BillingService.pay, pk)

    @swagger_auto_schema(
        request_body=RefundSerializer,
        manual_parameters=[idempotency_header],
        responses={201: InvoiceSerializer, 200: 'Idempotent replay', 409: 'Over-refund'},
    )
    @action(detail=True, methods=['post'], permission_classes=[IsFinance])
    def refund(self, request, pk=None):
        return self._handle_money(RefundSerializer, BillingService.refund, pk)

    @swagger_auto_schema(request_body=DiscountSerializer, responses={200: InvoiceSerializer})
    @action(detail=True, methods=['post'], permission_classes=[IsFinanceOrStaff])
    def discount(self, request, pk=None):
        serializer = DiscountSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        invoice = BillingService.set_discount(request.user, pk, **serializer.validated_data)
        return Response(self._serialize_invoice(invoice), status=status.HTTP_200_OK)

    @swagger_auto_schema(query_serializer=ReportQuerySerializer)
    @action(detail=False, methods=['get'], permission_classes=[IsFinance])
    def report(self, request):
        query = ReportQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        data = query.validated_data
        user = request.user
        scoped_branch = (
            user.branch_id
            if not user.is_superuser and user.role != User.ADMIN and user.branch_id
            else data.get('branch')
        )
        result = BillingService.financial_report(
            start_date=data.get('start_date'),
            end_date=data.get('end_date'),
            branch_id=scoped_branch,
        )
        return Response(result, status=status.HTTP_200_OK)


class TransactionViewSet(ReadOnlyModelViewSet):
    serializer_class = TransactionSerializer
    permission_classes = [IsFinance]
    pagination_class = DefaultPagination
    filter_backends = [DjangoFilterBackend]
    filterset_fields = ['branch', 'type', 'method', 'invoice']

    def get_queryset(self):
        if is_schema_view(self):
            return Transaction.objects.none()
        queryset = Transaction.objects.select_related('invoice__patient', 'branch', 'created_by')
        user = self.request.user
        if not user.is_superuser and user.role != User.ADMIN and user.branch_id:
            queryset = queryset.filter(branch_id=user.branch_id)
        return queryset

    @action(detail=False, methods=['get'], permission_classes=[IsFinance])
    def export(self, request):
        response = HttpResponse(content_type='text/csv')
        response['Content-Disposition'] = f'attachment; filename="ledger-{timezone.localdate()}.csv"'
        writer = csv.writer(response)
        writer.writerow([
            'Date', 'Branch', 'Invoice', 'Patient', 'Type',
            'Method', 'Amount', 'Reference', 'Reason', 'Recorded by',
        ])
        for row in self.filter_queryset(self.get_queryset()).order_by('created_at', 'id').iterator(chunk_size=500):
            signed_amount = row.amount if row.type == Transaction.PAYMENT else -row.amount
            writer.writerow([
                f'{timezone.localtime(row.created_at):%Y-%m-%d %H:%M}',
                row.branch.name if row.branch else 'Unassigned',
                row.invoice.number,
                self._safe_csv(row.invoice.patient.full_name),
                row.type,
                row.method,
                signed_amount,
                self._safe_csv(row.reference),
                self._safe_csv(row.reason),
                row.created_by.get_full_name(),
            ])
        return response

    @staticmethod
    def _safe_csv(text):
        return f"'{text}" if text and text[:1] in ('=', '+', '-', '@', '\t', '\r') else text
