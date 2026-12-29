from django.db.models import Prefetch, Q
from django.shortcuts import get_object_or_404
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
from api.permissions import (
    IsAdminOrReadOnly,
    IsLabPersonnel,
    IsLabTech,
    IsPathologist,
    IsStaff,
    is_front_desk,
    is_schema_view,
    limit_to_branch,
)
from audit.mixins import AuditedWritesMixin
from audit.services import AuditService
from diagnostic.models import Report, SampleLog, Test, TestOrder, TestOrderItem
from diagnostic.permissions import TestOrderPermission
from diagnostic.serializers import (
    CancelTestItemSerializer,
    CreateTestOrderSerializer,
    LabItemSerializer,
    ReportSerializer,
    SampleLogSerializer,
    SubmitResultsSerializer,
    TestOrderSerializer,
    TestSerializer,
    VersionReasonSerializer,
    VersionSerializer,
)
from diagnostic.services import DiagnosticService
from users.models import User

# Create your views here.


class TestViewSet(AuditedWritesMixin, ModelViewSet):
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
        if user.is_superuser or user.role == User.ADMIN:
            return queryset
        if user.role in (User.STAFF, User.LAB_TECH, User.PATHOLOGIST):
            return limit_to_branch(queryset, user)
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
    permission_classes = [IsLabPersonnel]
    pagination_class = DefaultPagination
    filter_backends = [DjangoFilterBackend, SearchFilter]
    filterset_fields = ['status', 'order__branch', 'assigned_to']
    search_fields = ['sample_code', 'order__patient__full_name', 'test__name']

    def get_queryset(self):
        if is_schema_view(self):
            return TestOrderItem.objects.none()
        queryset = TestOrderItem.objects.select_related(
            'test', 'order__patient', 'order__branch', 'assigned_to',
        ).prefetch_related(
            Prefetch(
                'reports',
                queryset=Report.objects.select_related('prepared_by', 'reviewed_by').order_by('-version_no'),
            )
        )
        user = self.request.user
        if not user.is_superuser and user.role != User.ADMIN and user.branch_id:
            queryset = queryset.filter(order__branch_id=user.branch_id)
        if self.request.query_params.get('overdue') == 'true':
            queryset = queryset.filter(
                status__in=TestOrderItem.OVERDUE_STATUSES,
                due_at__lt=timezone.now(),
            )
        if self.action == 'list':
            if self.request.query_params.get('status') == TestOrderItem.READY:
                return queryset.order_by('-updated_at')
            return queryset.order_by('due_at', 'id')
        return queryset

    @action(detail=False, methods=['get'], permission_classes=[IsLabPersonnel])
    def summary(self, request):
        queryset = TestOrderItem.objects.all()
        user = request.user
        if not user.is_superuser and user.role != User.ADMIN and user.branch_id:
            queryset = queryset.filter(order__branch_id=user.branch_id)
        else:
            branch = request.query_params.get('branch')
            if branch and branch.isdigit():
                queryset = queryset.filter(order__branch_id=branch)
        return Response(DiagnosticService.summary(queryset), status=status.HTTP_200_OK)

    @swagger_auto_schema(responses={200: SampleLogSerializer(many=True)})
    @action(detail=True, methods=['get'], permission_classes=[IsLabPersonnel])
    def timeline(self, request, pk=None):
        item = get_object_or_404(limit_to_branch(TestOrderItem.objects.all(), request.user, 'order__branch'), pk=pk)
        logs = SampleLog.objects.filter(item=item).select_related('actor')
        return Response(SampleLogSerializer(logs, many=True).data, status=status.HTTP_200_OK)

    @swagger_auto_schema(request_body=VersionSerializer, responses={200: LabItemSerializer})
    @action(detail=True, methods=['post'], permission_classes=[IsLabTech])
    def collect(self, request, pk=None):
        serializer = VersionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        item = DiagnosticService.collect_sample(
            request.user, pk, version=serializer.validated_data.get('version'),
        )
        return Response(LabItemSerializer(item, context={'request': request}).data, status=status.HTTP_200_OK)

    @swagger_auto_schema(request_body=VersionSerializer, responses={200: LabItemSerializer})
    @action(detail=True, methods=['post'], permission_classes=[IsLabTech])
    def start(self, request, pk=None):
        serializer = VersionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        item = DiagnosticService.start_test(
            request.user, pk, version=serializer.validated_data.get('version'),
        )
        return Response(LabItemSerializer(item, context={'request': request}).data, status=status.HTTP_200_OK)

    @swagger_auto_schema(request_body=VersionReasonSerializer, responses={200: LabItemSerializer})
    @action(detail=True, methods=['post'], permission_classes=[IsLabTech])
    def reject_sample(self, request, pk=None):
        serializer = VersionReasonSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        item = DiagnosticService.reject_sample(
            request.user,
            pk,
            reason=serializer.validated_data['reason'],
            version=serializer.validated_data.get('version'),
        )
        return Response(LabItemSerializer(item, context={'request': request}).data, status=status.HTTP_200_OK)

    @swagger_auto_schema(request_body=SubmitResultsSerializer, responses={200: LabItemSerializer})
    @action(detail=True, methods=['post'], permission_classes=[IsLabTech])
    def submit(self, request, pk=None):
        serializer = SubmitResultsSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        item = DiagnosticService.submit_results(
            actor=request.user,
            item_id=pk,
            values=serializer.validated_data['values'],
            remarks=serializer.validated_data.get('remarks', ''),
            version=serializer.validated_data.get('version'),
        )
        return Response(LabItemSerializer(item, context={'request': request}).data, status=status.HTTP_200_OK)

    @swagger_auto_schema(request_body=VersionSerializer, responses={200: LabItemSerializer})
    @action(detail=True, methods=['post'], permission_classes=[IsPathologist])
    def approve(self, request, pk=None):
        serializer = VersionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        item = DiagnosticService.approve_report(
            request.user, pk, version=serializer.validated_data.get('version'),
        )
        return Response(LabItemSerializer(item, context={'request': request}).data, status=status.HTTP_200_OK)

    @swagger_auto_schema(request_body=VersionReasonSerializer, responses={200: LabItemSerializer})
    @action(detail=True, methods=['post'], permission_classes=[IsPathologist])
    def send_back(self, request, pk=None):
        serializer = VersionReasonSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        item = DiagnosticService.send_back(
            request.user,
            pk,
            reason=serializer.validated_data['reason'],
            version=serializer.validated_data.get('version'),
        )
        return Response(LabItemSerializer(item, context={'request': request}).data, status=status.HTTP_200_OK)

    @swagger_auto_schema(request_body=VersionReasonSerializer, responses={200: LabItemSerializer})
    @action(detail=True, methods=['post'], permission_classes=[IsPathologist])
    def amend(self, request, pk=None):
        serializer = VersionReasonSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        item = DiagnosticService.amend_report(
            request.user,
            pk,
            reason=serializer.validated_data['reason'],
            version=serializer.validated_data.get('version'),
        )
        return Response(LabItemSerializer(item, context={'request': request}).data, status=status.HTTP_200_OK)

    @swagger_auto_schema(request_body=VersionSerializer, responses={200: LabItemSerializer})
    @action(detail=True, methods=['post'], permission_classes=[IsStaff])
    def deliver(self, request, pk=None):
        serializer = VersionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        item = DiagnosticService.mark_delivered(
            request.user, pk, version=serializer.validated_data.get('version'),
        )
        return Response(LabItemSerializer(item, context={'request': request}).data, status=status.HTTP_200_OK)

    @swagger_auto_schema(request_body=CancelTestItemSerializer, responses={200: LabItemSerializer})
    @action(detail=True, methods=['post'], permission_classes=[IsStaff])
    def cancel(self, request, pk=None):
        serializer = CancelTestItemSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        item = DiagnosticService.cancel_item(
            request.user,
            pk,
            reason=serializer.validated_data.get('reason', ''),
            version=serializer.validated_data.get('version'),
        )
        return Response(LabItemSerializer(item, context={'request': request}).data, status=status.HTTP_200_OK)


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
            'reviewed_by',
        ).filter(status=Report.READY)
        user = self.request.user
        if user.is_superuser or user.role in (User.STAFF, User.ADMIN):
            # The desk hands over old reports whichever branch made them; opening one is logged.
            return queryset
        if user.role in (User.LAB_TECH, User.PATHOLOGIST):
            return limit_to_branch(queryset, user, 'item__order__branch')
        if user.role == User.DOCTOR:
            return queryset.filter(
                Q(item__order__referred_by__user=user)
                | Q(item__order__patient__appointments__doctor__user=user)
            ).distinct()
        return queryset.filter(item__order__patient__user=user)

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context['hide_results'] = self.action == 'list' and is_front_desk(self.request.user)
        return context

    def retrieve(self, request, *args, **kwargs):
        report = self.get_object()
        if not request.user.is_superuser and request.user.role == User.PATIENT and report.first_viewed_at is None:
            now = timezone.now()
            Report.objects.filter(pk=report.pk, first_viewed_at__isnull=True).update(first_viewed_at=now)
            report.first_viewed_at = now
        elif request.user.pk != report.item.order.patient.user_id:
            AuditService.record(
                request.user,
                'report.viewed',
                report,
                branch_id=report.item.order.branch_id,
            )
        return Response(self.get_serializer(report).data)
