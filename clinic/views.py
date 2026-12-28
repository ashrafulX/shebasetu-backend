from django.db import IntegrityError
from django.db.models import Count, Prefetch, Q
from django_filters.rest_framework import DjangoFilterBackend
from drf_yasg.utils import swagger_auto_schema
from rest_framework.decorators import action
from rest_framework.filters import OrderingFilter, SearchFilter
from rest_framework.response import Response
from rest_framework.viewsets import ModelViewSet

from api.exceptions import ConflictError
from api.pagination import DefaultPagination
from api.permissions import IsAdminOrReadOnly
from clinic.models import Clinic, Doctor, DoctorSchedule
from clinic.serializers import (
    ClinicSerializer,
    DaySlotsSerializer,
    DoctorSerializer,
    ScheduleSerializer,
    SlotQuerySerializer,
)
from clinic.services import ScheduleService, SlotService

# Create your views here.


class ClinicViewSet(ModelViewSet):
    queryset = Clinic.objects.annotate(
        doctor_count=Count('doctors', filter=Q(doctors__is_active=True)),
    ).order_by('name')
    serializer_class = ClinicSerializer
    permission_classes = [IsAdminOrReadOnly]
    pagination_class = DefaultPagination
    filter_backends = [SearchFilter, OrderingFilter]
    search_fields = ['name', 'code', 'address']
    ordering_fields = ['name', 'created_at']


class DoctorViewSet(ModelViewSet):
    serializer_class = DoctorSerializer
    permission_classes = [IsAdminOrReadOnly]
    pagination_class = DefaultPagination
    filter_backends = [DjangoFilterBackend, SearchFilter, OrderingFilter]
    filterset_fields = ['clinic', 'specialty', 'is_active']
    search_fields = ['user__first_name', 'user__last_name', 'specialty', 'clinic__name']
    ordering_fields = ['consultation_fee']

    def get_queryset(self):
        queryset = Doctor.objects.select_related('user', 'clinic')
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
            instance = serializer.save(**extra)
        except IntegrityError:
            raise ConflictError('This user is already registered as a doctor.', code='doctor_exists')
        instance._prefetched_objects_cache = {'schedules': []}

    @swagger_auto_schema(query_serializer=SlotQuerySerializer, responses={200: DaySlotsSerializer(many=True)})
    @action(detail=True, methods=['get'])
    def slots(self, request, pk=None, clinic_pk=None):
        query = SlotQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        doctor = self.get_object()
        data = SlotService.day(doctor, query.validated_data['date'])
        return Response(DaySlotsSerializer(data, many=True).data)


class ScheduleViewSet(ModelViewSet):
    queryset = DoctorSchedule.objects.select_related('doctor__user', 'doctor__clinic')
    serializer_class = ScheduleSerializer
    permission_classes = [IsAdminOrReadOnly]
    pagination_class = DefaultPagination
    filter_backends = [DjangoFilterBackend]
    filterset_fields = ['doctor', 'weekday', 'is_active']

    def perform_create(self, serializer):
        serializer.instance = ScheduleService.create_schedule(**serializer.validated_data)

    def perform_update(self, serializer):
        serializer.instance = ScheduleService.update_schedule(
            serializer.instance, **serializer.validated_data,
        )
