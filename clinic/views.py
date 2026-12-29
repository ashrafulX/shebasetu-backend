from django.db import IntegrityError
from django.db.models import Count, Prefetch, Q
from django_filters.rest_framework import DjangoFilterBackend
from drf_yasg.utils import swagger_auto_schema
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.filters import OrderingFilter, SearchFilter
from rest_framework.mixins import CreateModelMixin, ListModelMixin, RetrieveModelMixin
from rest_framework.response import Response
from rest_framework.viewsets import GenericViewSet, ModelViewSet

from api.exceptions import BusinessRuleError, ConflictError
from api.pagination import DefaultPagination
from api.permissions import IsAdminOrReadOnly, IsDoctor, is_schema_view
from audit.mixins import AuditedWritesMixin
from clinic.models import Branch, Clinic, Doctor, DoctorLeave, DoctorSchedule
from clinic.permissions import LeavePermission
from clinic.serializers import (
    BranchSerializer,
    ClinicSerializer,
    DaySlotsSerializer,
    DoctorSerializer,
    EmergencyLeaveSerializer,
    LeaveSerializer,
    ScheduleSerializer,
    SlotQuerySerializer,
)
from clinic.services import ScheduleService, SlotService
from users.models import User

# Create your views here.


class ClinicViewSet(AuditedWritesMixin, ModelViewSet):
    queryset = Clinic.objects.annotate(
        doctor_count=Count('doctors', filter=Q(doctors__is_active=True)),
    ).order_by('name')
    serializer_class = ClinicSerializer
    permission_classes = [IsAdminOrReadOnly]
    pagination_class = DefaultPagination
    filter_backends = [SearchFilter, OrderingFilter]
    search_fields = ['name', 'code', 'address']
    ordering_fields = ['name', 'created_at']


class BranchViewSet(AuditedWritesMixin, ModelViewSet):
    serializer_class = BranchSerializer
    permission_classes = [IsAdminOrReadOnly]
    pagination_class = DefaultPagination
    filter_backends = [DjangoFilterBackend, SearchFilter]
    filterset_fields = ['clinic', 'is_active']
    search_fields = ['name', 'code', 'address']

    def get_queryset(self):
        queryset = Branch.objects.select_related('clinic')
        clinic_pk = self.kwargs.get('clinic_pk')
        if clinic_pk is not None:
            queryset = queryset.filter(clinic_id=clinic_pk)
        return queryset

    def perform_create(self, serializer):
        extra = {}
        clinic_pk = self.kwargs.get('clinic_pk')
        if clinic_pk is not None:
            extra['clinic_id'] = clinic_pk
        try:
            super().perform_create(serializer, **extra)
        except IntegrityError:
            raise ConflictError('A branch with this name or code already exists.', code='branch_exists')


class DoctorViewSet(AuditedWritesMixin, ModelViewSet):
    serializer_class = DoctorSerializer
    permission_classes = [IsAdminOrReadOnly]
    pagination_class = DefaultPagination
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_fields = ['clinic', 'branch', 'specialty', 'is_active']
    search_fields = ['user__first_name', 'user__last_name', 'specialty', 'clinic__name', 'branch__name']
    ordering_fields = ['consultation_fee']

    def get_queryset(self):
        queryset = Doctor.objects.select_related('user', 'clinic', 'branch')
        clinic_pk = self.kwargs.get('clinic_pk')
        if clinic_pk is not None:
            queryset = queryset.filter(clinic_id=clinic_pk)
        if self.action == 'slots':
            return queryset
        return queryset.prefetch_related(
            Prefetch(
                'schedules',
                queryset=DoctorSchedule.objects.filter(is_active=True).order_by('weekday', 'start_time'),
            )
        )

    def perform_create(self, serializer):
        extra = {}
        clinic_pk = self.kwargs.get('clinic_pk')
        if clinic_pk is not None:
            extra['clinic_id'] = clinic_pk
        try:
            super().perform_create(serializer, **extra)
        except IntegrityError:
            raise ConflictError('This user is already registered as a doctor.', code='doctor_exists')
        serializer.instance._prefetched_objects_cache = {'schedules': []}

    @swagger_auto_schema(query_serializer=SlotQuerySerializer, responses={200: DaySlotsSerializer(many=True)})
    @action(detail=True, methods=['get'])
    def slots(self, request, pk=None, clinic_pk=None):
        query = SlotQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        doctor = self.get_object()
        target_date = query.validated_data['date']
        own_visits = ()
        if request.user.is_authenticated and request.user.role == User.PATIENT:
            from appointment.services import AppointmentService

            own_visits = AppointmentService.visits_on(target_date, patient__user=request.user)
        data = SlotService.day(doctor, target_date, own_visits)
        return Response(DaySlotsSerializer(data, many=True).data)


class ScheduleViewSet(AuditedWritesMixin, ModelViewSet):
    queryset = DoctorSchedule.objects.select_related('doctor__user', 'doctor__clinic')
    serializer_class = ScheduleSerializer
    permission_classes = [IsAdminOrReadOnly]
    pagination_class = DefaultPagination
    filter_backends = [DjangoFilterBackend]
    filterset_fields = ['doctor', 'weekday', 'is_active']

    def perform_create(self, serializer):
        serializer.instance = ScheduleService.create_schedule(
            actor=self.request.user, **serializer.validated_data,
        )

    def perform_update(self, serializer):
        serializer.instance = ScheduleService.update_schedule(
            serializer.instance, actor=self.request.user, **serializer.validated_data,
        )


class LeaveViewSet(CreateModelMixin, ListModelMixin, RetrieveModelMixin, GenericViewSet):
    serializer_class = LeaveSerializer
    permission_classes = [LeavePermission]
    pagination_class = DefaultPagination
    filter_backends = [DjangoFilterBackend]
    filterset_fields = ['doctor', 'is_active']

    def get_queryset(self):
        if is_schema_view(self):
            return DoctorLeave.objects.none()
        queryset = DoctorLeave.objects.select_related('doctor__user')
        user = self.request.user
        if not user.is_superuser and user.role == User.DOCTOR:
            return queryset.filter(doctor__user=user)
        return queryset

    def _resolve_doctor_id(self, user, data):
        doctor_obj = data.pop('doctor', None)
        if not user.is_superuser and user.role == User.DOCTOR:
            doctor_id = Doctor.objects.filter(user=user).values_list('id', flat=True).first()
            if doctor_id is None:
                raise BusinessRuleError('Doctor profile not found for this account.', code='doctor_not_found')
            return doctor_id
        if doctor_obj is None:
            raise BusinessRuleError('Select a doctor.', code='doctor_required')
        return doctor_obj.pk

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        doctor_id = self._resolve_doctor_id(request.user, data)
        leave, affected = ScheduleService.add_leave(actor=request.user, doctor_id=doctor_id, **data)
        return Response(
            {**self.get_serializer(leave).data, 'affected_appointments': affected},
            status=status.HTTP_201_CREATED,
        )

    @swagger_auto_schema(request_body=EmergencyLeaveSerializer, responses={201: LeaveSerializer})
    @action(detail=False, methods=['post'], permission_classes=[IsDoctor])
    def emergency(self, request):
        serializer = EmergencyLeaveSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = dict(serializer.validated_data)
        doctor_id = self._resolve_doctor_id(request.user, data)
        leave, affected = ScheduleService.emergency_leave(
            actor=request.user,
            doctor_id=doctor_id,
            reason=data['reason'],
            end_date=data.get('end_date'),
        )
        return Response(
            {**self.get_serializer(leave).data, 'affected_appointments': affected},
            status=status.HTTP_201_CREATED,
        )

    @swagger_auto_schema(request_body=None, responses={200: LeaveSerializer})
    @action(detail=True, methods=['post'])
    def cancel(self, request, pk=None):
        leave = ScheduleService.cancel_leave(request.user, pk)
        return Response(self.get_serializer(leave).data, status=status.HTTP_200_OK)
