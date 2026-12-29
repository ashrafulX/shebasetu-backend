from django.utils import timezone
from rest_framework import serializers

from appointment.models import Appointment, Consultation, ConsultationRevision
from patient.models import Patient


class AppointmentSerializer(serializers.ModelSerializer):
    patient_name = serializers.CharField(source='patient.full_name', read_only=True)
    patient_mrn = serializers.CharField(source='patient.mrn', read_only=True)
    doctor_name = serializers.CharField(source='doctor.name', read_only=True)
    specialty = serializers.CharField(source='doctor.specialty', read_only=True)
    clinic_name = serializers.CharField(source='clinic.name', read_only=True)
    branch_name = serializers.CharField(source='branch.name', default=None, read_only=True)
    room = serializers.CharField(source='schedule.room', read_only=True)
    status_label = serializers.CharField(source='get_status_display', read_only=True)

    class Meta:
        model = Appointment
        fields = [
            'id', 'patient', 'patient_name', 'patient_mrn',
            'doctor', 'doctor_name', 'specialty',
            'clinic', 'clinic_name', 'branch_name', 'schedule', 'room',
            'date', 'start_time', 'serial', 'status', 'status_label',
            'reason', 'cancel_reason',
            'checked_in_at', 'called_at', 'completed_at', 'missed_calls',
            'created_at',
        ]
        read_only_fields = [
            'id', 'serial', 'status', 'cancel_reason',
            'checked_in_at', 'called_at', 'completed_at', 'missed_calls', 'created_at',
        ]


class BookAppointmentSerializer(serializers.Serializer):
    schedule = serializers.IntegerField()
    date = serializers.DateField()
    start_time = serializers.TimeField()
    patient = serializers.PrimaryKeyRelatedField(queryset=Patient.objects.all(), required=False)
    reason = serializers.CharField(max_length=300, required=False, allow_blank=True, default='')

    def validate_date(self, value):
        if value < timezone.localdate():
            raise serializers.ValidationError('Date cannot be in the past.')
        return value


class CancelAppointmentSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=300, required=False, allow_blank=True, default='')


class RescheduleAppointmentSerializer(serializers.Serializer):
    schedule = serializers.IntegerField()
    date = serializers.DateField()
    start_time = serializers.TimeField()

    def validate_date(self, value):
        if value < timezone.localdate():
            raise serializers.ValidationError('Date cannot be in the past.')
        return value


class ConsultationSerializer(serializers.ModelSerializer):
    class Meta:
        model = Consultation
        fields = [
            'id', 'appointment', 'diagnosis', 'prescription',
            'advice', 'follow_up_date', 'version', 'created_at', 'updated_at',
        ]
        read_only_fields = ['id', 'appointment', 'version', 'created_at', 'updated_at']


class ConsultationRevisionSerializer(serializers.ModelSerializer):
    recorded_by_name = serializers.CharField(source='recorded_by.get_full_name', read_only=True)

    class Meta:
        model = ConsultationRevision
        fields = [
            'version', 'diagnosis', 'prescription', 'advice',
            'follow_up_date', 'recorded_by_name', 'recorded_at',
        ]


class RecordConsultationSerializer(serializers.Serializer):
    diagnosis = serializers.CharField(max_length=2000)
    prescription = serializers.CharField(max_length=4000, required=False, allow_blank=True)
    advice = serializers.CharField(max_length=2000, required=False, allow_blank=True)
    follow_up_date = serializers.DateField(required=False, allow_null=True)
    version = serializers.IntegerField(required=False)


class LiveAppointmentSerializer(serializers.Serializer):
    appointment_id = serializers.UUIDField()
    status = serializers.CharField()
    status_label = serializers.CharField()
    my_serial = serializers.IntegerField()
    now_serving = serializers.IntegerField(allow_null=True)
    ahead = serializers.IntegerField(allow_null=True)
    doctor_id = serializers.IntegerField()
    doctor_name = serializers.CharField()
    clinic_name = serializers.CharField()
    room = serializers.CharField()
    date = serializers.DateField()
    start_time = serializers.TimeField()
    is_today = serializers.BooleanField()
    pace_minutes = serializers.IntegerField(allow_null=True)
    estimated_time = serializers.CharField(allow_null=True)


class QueueSummarySerializer(serializers.Serializer):
    id = serializers.IntegerField()
    doctor_id = serializers.IntegerField()
    doctor_name = serializers.CharField()
    specialty = serializers.CharField()
    clinic_id = serializers.IntegerField()
    clinic_name = serializers.CharField()
    branch_id = serializers.IntegerField(allow_null=True)
    branch_name = serializers.CharField(allow_null=True)
    room = serializers.CharField()
    start_time = serializers.TimeField()
    end_time = serializers.TimeField()
    now_serving = serializers.IntegerField(allow_null=True)
    waiting_count = serializers.IntegerField()
    completed_count = serializers.IntegerField()
    total_count = serializers.IntegerField()
    pace_minutes = serializers.IntegerField()


class PublicQueueDisplaySerializer(serializers.Serializer):
    doctor_id = serializers.IntegerField()
    doctor_name = serializers.CharField()
    clinic_name = serializers.CharField()
    room = serializers.CharField()
    now_serving = serializers.IntegerField(allow_null=True)
    next_serials = serializers.ListField(child=serializers.IntegerField())
    waiting_count = serializers.IntegerField()
    pace_minutes = serializers.IntegerField()
