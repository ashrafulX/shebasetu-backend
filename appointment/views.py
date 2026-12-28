from django_filters.rest_framework import DjangoFilterBackend
from drf_yasg.utils import swagger_auto_schema
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.filters import SearchFilter
from rest_framework.response import Response
from rest_framework.viewsets import ReadOnlyModelViewSet

from api.exceptions import BusinessRuleError
from api.pagination import DefaultPagination
from api.permissions import RolePermission, is_schema_view
from appointment.models import Appointment
from appointment.serializers import (
    AppointmentSerializer,
    BookAppointmentSerializer,
    CancelAppointmentSerializer,
)
from appointment.services import AppointmentService
from patient.models import Patient
from users.models import User

# Create your views here.


class AppointmentViewSet(ReadOnlyModelViewSet):
    serializer_class = AppointmentSerializer
    permission_classes = [RolePermission]
    action_roles = {
        'list': (User.PATIENT, User.DOCTOR, User.STAFF, User.ADMIN),
        'retrieve': (User.PATIENT, User.DOCTOR, User.STAFF, User.ADMIN),
        'create': (User.PATIENT, User.STAFF, User.ADMIN),
        'cancel': (User.PATIENT, User.DOCTOR, User.STAFF, User.ADMIN),
    }
    pagination_class = DefaultPagination
    filter_backends = [DjangoFilterBackend, SearchFilter]
    filterset_fields = ['date', 'status', 'doctor', 'clinic', 'schedule']
    search_fields = ['patient__full_name', 'patient__phone', 'doctor__user__first_name']

    def get_queryset(self):
        if is_schema_view(self):
            return Appointment.objects.none()
        queryset = Appointment.objects.select_related(
            'patient__user', 'doctor__user', 'clinic', 'schedule',
        )
        user = self.request.user
        if user.is_superuser or user.role in (User.STAFF, User.ADMIN):
            return queryset
        if user.role == User.DOCTOR:
            return queryset.filter(doctor__user=user)
        return queryset.filter(patient__user=user)

    @swagger_auto_schema(
        request_body=BookAppointmentSerializer,
        responses={201: AppointmentSerializer, 409: 'Slot already taken'},
    )
    def create(self, request):
        serializer = BookAppointmentSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        if request.user.is_superuser or request.user.role in (User.STAFF, User.ADMIN):
            patient = data.get('patient')
            if not patient:
                raise BusinessRuleError('Select a patient to book an appointment.', code='patient_required')
        else:
            patient = Patient.objects.filter(user=request.user).first()
            if not patient:
                raise BusinessRuleError(
                    'Please create your patient profile before booking an appointment.',
                    code='patient_profile_required',
                )

        appointment = AppointmentService.book(
            actor=request.user,
            patient=patient,
            schedule_id=data['schedule'],
            target_date=data['date'],
            start_time=data['start_time'],
            reason=data.get('reason', ''),
        )
        return Response(AppointmentSerializer(appointment).data, status=status.HTTP_201_CREATED)

    @swagger_auto_schema(
        request_body=CancelAppointmentSerializer,
        responses={200: AppointmentSerializer, 409: 'Appointment cannot be cancelled'},
    )
    @action(detail=True, methods=['post'])
    def cancel(self, request, pk=None):
        serializer = CancelAppointmentSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        appointment = AppointmentService.cancel(
            actor=request.user,
            appointment_id=pk,
            reason=serializer.validated_data.get('reason', ''),
        )
        return Response(AppointmentSerializer(appointment).data, status=status.HTTP_200_OK)
