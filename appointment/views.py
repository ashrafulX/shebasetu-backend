import hashlib
import json
import time as time_mod

from django.http import Http404, HttpResponse, StreamingHttpResponse
from django.utils import timezone
from django_filters.rest_framework import DjangoFilterBackend
from drf_yasg import openapi
from drf_yasg.utils import swagger_auto_schema
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.filters import SearchFilter
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.viewsets import GenericViewSet, ReadOnlyModelViewSet

from api.exceptions import BusinessRuleError
from api.pagination import DefaultPagination
from api.permissions import (
    IsDoctor,
    IsDoctorOrStaff,
    IsPatientOrStaff,
    IsStaff,
    is_schema_view,
)
from appointment.models import Appointment
from appointment.serializers import (
    AppointmentSerializer,
    BookAppointmentSerializer,
    CancelAppointmentSerializer,
    ConsultationSerializer,
    LiveAppointmentSerializer,
    PublicQueueDisplaySerializer,
    QueueSummarySerializer,
    RecordConsultationSerializer,
    RescheduleAppointmentSerializer,
)
from appointment.services import AppointmentService, ConsultationService, QueueService
from clinic.models import DoctorSchedule
from patient.models import Patient
from users.models import User

# Create your views here.


def _etag_response(request, payload):
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()[:16]
    etag = f'"{digest}"'
    if request.headers.get('If-None-Match') == etag:
        response = HttpResponse(status=status.HTTP_304_NOT_MODIFIED)
    else:
        response = Response(payload, status=status.HTTP_200_OK)
    response['ETag'] = etag
    response['Cache-Control'] = 'no-cache'
    return response


def _sse_response(event_name, fetch_payload, once=False, max_seconds=25, interval=2):
    def stream():
        last_encoded = None
        deadline = time_mod.monotonic() + max_seconds
        while True:
            encoded = json.dumps(fetch_payload(), sort_keys=True, default=str)
            if encoded != last_encoded:
                yield f'event: {event_name}\ndata: {encoded}\n\n'
                last_encoded = encoded
            else:
                yield ': keepalive\n\n'
            if once or time_mod.monotonic() >= deadline:
                break
            time_mod.sleep(interval)

    response = StreamingHttpResponse(stream(), content_type='text/event-stream')
    response['Cache-Control'] = 'no-cache'
    response['X-Accel-Buffering'] = 'no'
    return response


class AppointmentViewSet(ReadOnlyModelViewSet):
    serializer_class = AppointmentSerializer
    permission_classes = [IsAuthenticated]
    pagination_class = DefaultPagination
    filter_backends = [DjangoFilterBackend, SearchFilter]
    filterset_fields = ['date', 'status', 'doctor', 'clinic', 'branch', 'schedule']
    search_fields = ['patient__full_name', 'patient__phone', 'doctor__user__first_name']

    def get_permissions(self):
        if self.action == 'create':
            return [IsPatientOrStaff()]
        return super().get_permissions()

    def get_queryset(self):
        if is_schema_view(self):
            return Appointment.objects.none()
        queryset = Appointment.objects.select_related(
            'patient__user', 'doctor__user', 'clinic', 'schedule',
        )
        user = self.request.user
        if user.is_superuser or user.role == User.ADMIN:
            return queryset
        if user.role == User.STAFF:
            return queryset.filter(branch_id=user.branch_id) if user.branch_id else queryset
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

    @swagger_auto_schema(
        request_body=RescheduleAppointmentSerializer,
        responses={200: AppointmentSerializer, 409: 'Slot unavailable'},
    )
    @action(detail=True, methods=['post'])
    def reschedule(self, request, pk=None):
        serializer = RescheduleAppointmentSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        appointment = AppointmentService.reschedule(
            actor=request.user,
            appointment_id=pk,
            schedule_id=data['schedule'],
            target_date=data['date'],
            start_time=data['start_time'],
        )
        return Response(AppointmentSerializer(appointment).data, status=status.HTTP_200_OK)

    @swagger_auto_schema(
        request_body=RecordConsultationSerializer,
        responses={201: ConsultationSerializer, 200: ConsultationSerializer},
    )
    @action(detail=True, methods=['post'], permission_classes=[IsDoctor])
    def consultation(self, request, pk=None):
        serializer = RecordConsultationSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        record, created = ConsultationService.record(request.user, pk, **serializer.validated_data)
        return Response(
            ConsultationSerializer(record).data,
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )

    @swagger_auto_schema(request_body=None, responses={200: AppointmentSerializer})
    @action(detail=True, methods=['post'], permission_classes=[IsStaff])
    def check_in(self, request, pk=None):
        appointment = AppointmentService.check_in(request.user, pk)
        return Response(AppointmentSerializer(appointment).data, status=status.HTTP_200_OK)

    @swagger_auto_schema(request_body=None, responses={200: AppointmentSerializer})
    @action(detail=True, methods=['post'], permission_classes=[IsDoctor])
    def complete(self, request, pk=None):
        appointment = QueueService.complete(request.user, pk)
        return Response(AppointmentSerializer(appointment).data, status=status.HTTP_200_OK)

    @swagger_auto_schema(request_body=None, responses={200: AppointmentSerializer})
    @action(detail=True, methods=['post'], permission_classes=[IsDoctor])
    def skip(self, request, pk=None):
        appointment = QueueService.skip(request.user, pk)
        return Response(AppointmentSerializer(appointment).data, status=status.HTTP_200_OK)

    @staticmethod
    def _live_payload(appointment):
        today = timezone.localdate()
        body = {
            'appointment_id': appointment.id,
            'status': appointment.status,
            'status_label': appointment.get_status_display(),
            'my_serial': appointment.serial,
            'now_serving': None,
            'ahead': None,
            'doctor_id': appointment.doctor_id,
            'doctor_name': appointment.doctor.name,
            'clinic_name': appointment.clinic.name,
            'room': appointment.schedule.room,
            'date': appointment.date,
            'start_time': appointment.start_time,
            'is_today': False,
            'pace_minutes': None,
            'estimated_time': None,
        }
        if appointment.date == today:
            state = QueueService.state(appointment.schedule, today, light=True)
            position = state['positions'].get(appointment.pk, {})
            estimate = position.get('estimated_time')
            body.update({
                'is_today': True,
                'now_serving': state['current'].serial if state['current'] else None,
                'ahead': position.get('ahead'),
                'pace_minutes': state['pace_minutes'],
                'estimated_time': f'{timezone.localtime(estimate):%H:%M}' if estimate else None,
            })
        return LiveAppointmentSerializer(body).data

    @swagger_auto_schema(responses={200: LiveAppointmentSerializer, 304: 'Not Modified'})
    @action(detail=True, methods=['get'])
    def live(self, request, pk=None):
        appointment = self.get_object()
        return _etag_response(request, self._live_payload(appointment))

    @swagger_auto_schema(responses={200: openapi.Response('Server-Sent Events appointment stream')})
    @action(detail=True, methods=['get'])
    def stream(self, request, pk=None):
        appointment = self.get_object()
        once = request.query_params.get('once') in ('1', 'true')

        def fetch():
            fresh = self.get_queryset().get(pk=appointment.pk)
            return self._live_payload(fresh)

        return _sse_response('appointment', fetch, once=once)


class QueueViewSet(GenericViewSet):
    queryset = DoctorSchedule.objects.select_related('doctor__user', 'doctor__clinic')
    serializer_class = QueueSummarySerializer
    permission_classes = [IsDoctorOrStaff]
    pagination_class = None

    def get_permissions(self):
        if self.action in ('list', 'display', 'stream'):
            return [AllowAny()]
        return super().get_permissions()

    def get_queryset(self):
        queryset = super().get_queryset()
        if is_schema_view(self) or self.action in ('list', 'display', 'stream'):
            return queryset
        user = self.request.user
        if user.is_authenticated and not user.is_superuser and user.role == User.DOCTOR:
            return queryset.filter(doctor__user=user)
        return queryset

    @swagger_auto_schema(responses={200: QueueSummarySerializer(many=True)})
    def list(self, request):
        today = timezone.localdate()
        schedules = list(
            self.get_queryset()
            .filter(weekday=today.weekday(), is_active=True, doctor__is_active=True)
            .order_by('start_time', 'id')
        )
        overview = QueueService.today_overview(schedules)
        return Response(QueueSummarySerializer(overview, many=True).data)

    def retrieve(self, request, pk=None):
        schedule = self.get_object()
        state = QueueService.state(schedule, timezone.localdate(), light=False)
        rows = []
        for appointment in state['appointments']:
            position = state['positions'].get(appointment.pk, {})
            estimate = position.get('estimated_time')
            rows.append({
                **AppointmentSerializer(appointment).data,
                'ahead': position.get('ahead'),
                'estimated_time': f'{timezone.localtime(estimate):%H:%M}' if estimate else None,
            })
        return Response({
            'id': schedule.id,
            'doctor_id': schedule.doctor_id,
            'doctor_name': schedule.doctor.name,
            'clinic_name': schedule.doctor.clinic.name,
            'room': schedule.room,
            'start_time': schedule.start_time,
            'end_time': schedule.end_time,
            'now_serving': state['current'].serial if state['current'] else None,
            'next_appointment_id': str(state['waiting'][0].pk) if state['waiting'] else None,
            'waiting_count': len(state['waiting']),
            'pace_minutes': state['pace_minutes'],
            'appointments': rows,
        })

    @swagger_auto_schema(request_body=None, responses={200: AppointmentSerializer})
    @action(detail=True, methods=['post'], permission_classes=[IsDoctor])
    def call_next(self, request, pk=None):
        appointment = QueueService.call_next(request.user, pk)
        return Response(AppointmentSerializer(appointment).data, status=status.HTTP_200_OK)

    @staticmethod
    def _display_payload(schedule):
        state = QueueService.state(schedule, timezone.localdate(), light=True)
        data = {
            'doctor_id': schedule.doctor_id,
            'doctor_name': schedule.doctor.name,
            'clinic_name': schedule.doctor.clinic.name,
            'room': schedule.room,
            'now_serving': state['current'].serial if state['current'] else None,
            'next_serials': [a.serial for a in state['waiting'][:5]],
            'waiting_count': len(state['waiting']),
            'pace_minutes': state['pace_minutes'],
        }
        return PublicQueueDisplaySerializer(data).data

    @swagger_auto_schema(responses={200: PublicQueueDisplaySerializer, 304: 'Not Modified'})
    @action(detail=True, methods=['get'], permission_classes=[AllowAny])
    def display(self, request, pk=None):
        schedule = self.get_object()
        if not schedule.is_active:
            raise Http404('Schedule not found.')
        return _etag_response(request, self._display_payload(schedule))

    @swagger_auto_schema(responses={200: openapi.Response('Server-Sent Events queue display stream')})
    @action(detail=True, methods=['get'], permission_classes=[AllowAny])
    def stream(self, request, pk=None):
        schedule = self.get_object()
        if not schedule.is_active:
            raise Http404('Schedule not found.')
        once = request.query_params.get('once') in ('1', 'true')
        return _sse_response('queue', lambda: self._display_payload(schedule), once=once)
