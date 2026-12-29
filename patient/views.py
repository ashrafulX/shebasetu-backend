from drf_yasg.utils import swagger_auto_schema
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.viewsets import ModelViewSet

from api.filters import PhoneAwareSearchFilter
from api.pagination import DefaultPagination
from api.permissions import IsPatient, IsStaff, is_front_desk, is_schema_view
from appointment.models import Appointment
from appointment.serializers import ConsultationSerializer
from audit.mixins import AuditedWritesMixin
from audit.services import AuditService
from diagnostic.models import Report
from diagnostic.serializers import ReportHistorySerializer
from patient.models import Patient
from patient.permissions import PatientPermission
from patient.serializers import ClaimPatientSerializer, PatientSerializer
from patient.services import PatientService
from users.models import User

# Create your views here.


class PatientViewSet(AuditedWritesMixin, ModelViewSet):
    serializer_class = PatientSerializer
    permission_classes = [PatientPermission]
    pagination_class = DefaultPagination
    filter_backends = [PhoneAwareSearchFilter]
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

    @action(detail=False, methods=['get'], permission_classes=[IsStaff])
    def duplicates(self, request):
        phone = request.query_params.get('phone', '')
        matches = PatientService.find_duplicates(phone)
        return Response(PatientSerializer(matches, many=True).data, status=status.HTTP_200_OK)

    @swagger_auto_schema(request_body=None)
    @action(detail=True, methods=['post'], permission_classes=[IsStaff])
    def claim_code(self, request, pk=None):
        code, expires_at = PatientService.issue_claim_code(request.user, pk)
        return Response({'claim_code': code, 'expires_at': expires_at}, status=status.HTTP_200_OK)

    @swagger_auto_schema(request_body=ClaimPatientSerializer, responses={200: PatientSerializer})
    @action(detail=False, methods=['post'], permission_classes=[IsPatient])
    def claim(self, request):
        serializer = ClaimPatientSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        patient = PatientService.claim(
            request.user,
            claim_code=serializer.validated_data['claim_code'],
            date_of_birth=serializer.validated_data['date_of_birth'],
        )
        return Response(PatientSerializer(patient).data, status=status.HTTP_200_OK)

    @action(detail=True, methods=['get'])
    def history(self, request, pk=None):
        patient = self.get_object()
        front_desk = is_front_desk(request.user)
        if request.user.pk != patient.user_id:
            AuditService.record(
                request.user,
                'patient.history_viewed',
                patient,
                branch_id=patient.registered_branch_id,
            )
        appointments = list(
            Appointment.objects.filter(patient=patient)
            .select_related('doctor__user', 'clinic', 'branch', 'schedule', 'consultation')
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
                    'branch_name': appt.branch.name if appt.branch else None,
                    'room': appt.schedule.room,
                    'reason': appt.reason,
                    'consultation': (
                        ConsultationSerializer(appt.consultation).data
                        if not front_desk and getattr(appt, 'consultation', None) is not None
                        else None
                    ),
                }
                for appt in appointments
            ],
            'reports': ReportHistorySerializer(
                reports, many=True, context={'hide_results': front_desk},
            ).data,
        })
