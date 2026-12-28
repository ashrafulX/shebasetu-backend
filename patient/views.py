from rest_framework.decorators import action
from rest_framework.filters import SearchFilter
from rest_framework.response import Response
from rest_framework.viewsets import ModelViewSet

from api.pagination import DefaultPagination
from api.permissions import is_schema_view
from appointment.models import Appointment
from diagnostic.models import Report
from diagnostic.serializers import ReportHistorySerializer
from patient.models import Patient
from patient.permissions import PatientPermission
from patient.serializers import PatientSerializer
from patient.services import PatientService
from users.models import User

# Create your views here.


class PatientViewSet(ModelViewSet):
    serializer_class = PatientSerializer
    permission_classes = [PatientPermission]
    pagination_class = DefaultPagination
    filter_backends = [SearchFilter]
    search_fields = ['full_name', 'phone']

    def get_queryset(self):
        if is_schema_view(self):
            return Patient.objects.none()
        queryset = Patient.objects.select_related('user', 'registered_branch')
        user = self.request.user
        if user.is_superuser or user.role in (User.STAFF, User.ADMIN):
            return queryset
        if user.role == User.DOCTOR:
            return queryset.filter(appointments__doctor__user=user).distinct()
        return queryset.filter(user=user)

    def perform_create(self, serializer):
        serializer.instance = PatientService.register(self.request.user, **serializer.validated_data)

    def perform_update(self, serializer):
        serializer.instance = PatientService.update(
            self.request.user, serializer.instance, **serializer.validated_data,
        )

    @action(detail=True, methods=['get'])
    def history(self, request, pk=None):
        patient = self.get_object()
        appointments = list(
            Appointment.objects.filter(patient=patient)
            .select_related('doctor__user', 'clinic', 'schedule')
            .order_by('-date', '-start_time')[:50]
        )
        reports = list(
            Report.objects.filter(item__order__patient=patient, status=Report.READY)
            .select_related('item__test', 'item__order__branch', 'prepared_by')
            .order_by('-released_at')[:50]
        )
        return Response({
            'patient': PatientSerializer(patient).data,
            'appointments': [
                {
                    'id': str(appt.id),
                    'date': appt.date,
                    'start_time': appt.start_time,
                    'serial': appt.serial,
                    'status': appt.status,
                    'status_label': appt.get_status_display(),
                    'doctor_name': appt.doctor.name,
                    'clinic_name': appt.clinic.name,
                    'room': appt.schedule.room,
                    'reason': appt.reason,
                }
                for appt in appointments
            ],
            'reports': ReportHistorySerializer(reports, many=True).data,
        })
