from django.db.models import Prefetch, Q
from django.utils import timezone
from django_filters.rest_framework import DjangoFilterBackend
from drf_yasg.utils import swagger_auto_schema
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.filters import SearchFilter
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.viewsets import ModelViewSet, ReadOnlyModelViewSet

from api.pagination import DefaultPagination
from api.permissions import IsAdminOrReadOnly, IsDoctorOrStaff, IsStaff, is_schema_view
from diagnostic.models import Report, Test, TestOrder, TestOrderItem
from diagnostic.permissions import TestOrderPermission
from diagnostic.serializers import (
    CancelTestItemSerializer,
    CreateTestOrderSerializer,
    LabItemSerializer,
    ReleaseReportSerializer,
    ReportSerializer,
    TestOrderSerializer,
    TestSerializer,
)
from diagnostic.services import DiagnosticService
from users.models import User

# Create your views here.


class TestViewSet(ModelViewSet):
    queryset = Test.objects.filter(is_active=True)
    serializer_class = TestSerializer
    permission_classes = [IsAdminOrReadOnly]
    pagination_class = DefaultPagination
    filter_backends = [DjangoFilterBackend, SearchFilter]
    filterset_fields = ['category']
    search_fields = ['code', 'name', 'category']


class TestOrderViewSet(ReadOnlyModelViewSet):
    serializer_class = TestOrderSerializer
    permission_classes = [TestOrderPermission]
    pagination_class = DefaultPagination
    filter_backends = [DjangoFilterBackend]
    filterset_fields = ['patient', 'branch']

    def get_queryset(self):
        if is_schema_view(self):
            return TestOrder.objects.none()
        queryset = TestOrder.objects.select_related(
            'patient', 'branch', 'referred_by__user',
        ).prefetch_related(
            Prefetch(
                'items',
                queryset=TestOrderItem.objects.select_related('test').prefetch_related('reports'),
            )
        )
        user = self.request.user
        if user.is_superuser or user.role in (User.STAFF, User.ADMIN):
            return queryset
        if user.role == User.DOCTOR:
            return queryset.filter(referred_by__user=user)
        return queryset.filter(patient__user=user)

    @swagger_auto_schema(request_body=CreateTestOrderSerializer, responses={201: TestOrderSerializer})
    def create(self, request):
        serializer = CreateTestOrderSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        referred_by = None
        if not request.user.is_superuser and request.user.role == User.DOCTOR:
            referred_by = getattr(request.user, 'doctor', None)
        order = DiagnosticService.create_order(
            actor=request.user,
            patient=data['patient'],
            branch=data['branch'],
            test_ids=data['test_ids'],
            referred_by=referred_by,
        )
        return Response(TestOrderSerializer(order).data, status=status.HTTP_201_CREATED)


class TestOrderItemViewSet(ReadOnlyModelViewSet):
    serializer_class = LabItemSerializer
    permission_classes = [IsDoctorOrStaff]
    pagination_class = DefaultPagination
    filter_backends = [DjangoFilterBackend, SearchFilter]
    filterset_fields = ['status', 'order__branch']
    search_fields = ['sample_code', 'order__patient__full_name', 'test__name']

    def get_queryset(self):
        if is_schema_view(self):
            return TestOrderItem.objects.none()
        return TestOrderItem.objects.select_related(
            'test', 'order__patient', 'order__branch',
        ).prefetch_related(
            Prefetch('reports', queryset=Report.objects.order_by('-version_no')),
        )

    @swagger_auto_schema(request_body=None, responses={200: LabItemSerializer})
    @action(detail=True, methods=['post'], permission_classes=[IsStaff])
    def collect(self, request, pk=None):
        item = DiagnosticService.collect_sample(request.user, pk)
        return Response(LabItemSerializer(item).data, status=status.HTTP_200_OK)

    @swagger_auto_schema(request_body=None, responses={200: LabItemSerializer})
    @action(detail=True, methods=['post'], permission_classes=[IsStaff])
    def start(self, request, pk=None):
        item = DiagnosticService.start_test(request.user, pk)
        return Response(LabItemSerializer(item).data, status=status.HTTP_200_OK)

    @swagger_auto_schema(request_body=ReleaseReportSerializer, responses={200: LabItemSerializer})
    @action(detail=True, methods=['post'], permission_classes=[IsDoctorOrStaff])
    def release_report(self, request, pk=None):
        serializer = ReleaseReportSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        item = DiagnosticService.release_report(
            actor=request.user,
            item_id=pk,
            values=serializer.validated_data['values'],
            remarks=serializer.validated_data.get('remarks', ''),
        )
        return Response(LabItemSerializer(item).data, status=status.HTTP_200_OK)

    @swagger_auto_schema(request_body=None, responses={200: LabItemSerializer})
    @action(detail=True, methods=['post'], permission_classes=[IsStaff])
    def deliver(self, request, pk=None):
        item = DiagnosticService.mark_delivered(request.user, pk)
        return Response(LabItemSerializer(item).data, status=status.HTTP_200_OK)

    @swagger_auto_schema(request_body=CancelTestItemSerializer, responses={200: LabItemSerializer})
    @action(detail=True, methods=['post'], permission_classes=[IsStaff])
    def cancel(self, request, pk=None):
        serializer = CancelTestItemSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        item = DiagnosticService.cancel_item(
            request.user,
            pk,
            reason=serializer.validated_data.get('reason', ''),
        )
        return Response(LabItemSerializer(item).data, status=status.HTTP_200_OK)


class ReportViewSet(ReadOnlyModelViewSet):
    serializer_class = ReportSerializer
    permission_classes = [IsAuthenticated]
    pagination_class = DefaultPagination
    filter_backends = [DjangoFilterBackend]
    filterset_fields = ['item__order__branch', 'status']

    def get_queryset(self):
        if is_schema_view(self):
            return Report.objects.none()
        queryset = Report.objects.select_related(
            'item__test',
            'item__order__patient',
            'item__order__branch',
            'prepared_by',
        ).filter(status=Report.READY)
        user = self.request.user
        if user.is_superuser or user.role in (User.STAFF, User.ADMIN):
            return queryset
        if user.role == User.DOCTOR:
            return queryset.filter(
                Q(item__order__referred_by__user=user)
                | Q(item__order__patient__appointments__doctor__user=user)
            ).distinct()
        return queryset.filter(item__order__patient__user=user)

    def retrieve(self, request, *args, **kwargs):
        report = self.get_object()
        if not request.user.is_superuser and request.user.role == User.PATIENT and report.first_viewed_at is None:
            now = timezone.now()
            Report.objects.filter(pk=report.pk, first_viewed_at__isnull=True).update(first_viewed_at=now)
            report.first_viewed_at = now
        return Response(self.get_serializer(report).data)
