from django.utils import timezone
from rest_framework import serializers

from appointment.models import Appointment
from patient.models import Patient


class AppointmentSerializer(serializers.ModelSerializer):
    patient_name = serializers.CharField(source='patient.full_name', read_only=True)
    patient_mrn = serializers.CharField(source='patient.mrn', read_only=True)
    doctor_name = serializers.CharField(source='doctor.name', read_only=True)
    specialty = serializers.CharField(source='doctor.specialty', read_only=True)
    clinic_name = serializers.CharField(source='clinic.name', read_only=True)
    room = serializers.CharField(source='schedule.room', read_only=True)
    status_label = serializers.CharField(source='get_status_display', read_only=True)

    class Meta:
        model = Appointment
        fields = [
            'id', 'patient', 'patient_name', 'patient_mrn',
            'doctor', 'doctor_name', 'specialty',
            'clinic', 'clinic_name', 'schedule', 'room',
            'date', 'start_time', 'serial', 'status', 'status_label',
            'reason', 'cancel_reason', 'created_at',
        ]
        read_only_fields = ['id', 'serial', 'status', 'cancel_reason', 'created_at']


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
