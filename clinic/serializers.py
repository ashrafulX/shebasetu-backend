from rest_framework import serializers

from clinic.models import Clinic, Doctor, DoctorSchedule


class ClinicSerializer(serializers.ModelSerializer):
    doctor_count = serializers.IntegerField(read_only=True, default=0)

    class Meta:
        model = Clinic
        fields = ['id', 'name', 'code', 'address', 'phone', 'is_active', 'doctor_count', 'created_at']
        read_only_fields = ['is_active', 'created_at']


class DoctorScheduleInlineSerializer(serializers.ModelSerializer):
    weekday_name = serializers.CharField(source='get_weekday_display', read_only=True)

    class Meta:
        model = DoctorSchedule
        fields = ['id', 'weekday', 'weekday_name', 'start_time', 'end_time', 'slot_minutes', 'room']


class DoctorSerializer(serializers.ModelSerializer):
    name = serializers.CharField(read_only=True)
    clinic_name = serializers.CharField(source='clinic.name', read_only=True)
    schedules = DoctorScheduleInlineSerializer(many=True, read_only=True)

    class Meta:
        model = Doctor
        fields = [
            'id', 'user', 'name', 'clinic', 'clinic_name',
            'specialty', 'qualification', 'consultation_fee',
            'bio', 'is_active', 'schedules',
        ]
        read_only_fields = ['is_active']


class ScheduleSerializer(serializers.ModelSerializer):
    doctor_name = serializers.CharField(source='doctor.name', read_only=True)
    clinic_name = serializers.CharField(source='doctor.clinic.name', read_only=True)
    weekday_name = serializers.CharField(source='get_weekday_display', read_only=True)

    class Meta:
        model = DoctorSchedule
        fields = [
            'id', 'doctor', 'doctor_name', 'clinic_name',
            'weekday', 'weekday_name', 'start_time', 'end_time',
            'slot_minutes', 'room', 'is_active',
        ]
        read_only_fields = ['is_active']

    def validate(self, attrs):
        start_time = attrs.get('start_time', getattr(self.instance, 'start_time', None))
        end_time = attrs.get('end_time', getattr(self.instance, 'end_time', None))
        if start_time and end_time and end_time <= start_time:
            raise serializers.ValidationError({'end_time': 'End time must be after start time.'})
        return attrs


class SlotQuerySerializer(serializers.Serializer):
    date = serializers.DateField()


class SlotSerializer(serializers.Serializer):
    serial = serializers.IntegerField()
    start_time = serializers.TimeField()
    status = serializers.CharField()


class DaySlotsSerializer(serializers.Serializer):
    schedule_id = serializers.IntegerField()
    clinic_id = serializers.IntegerField()
    clinic_name = serializers.CharField()
    room = serializers.CharField()
    slot_minutes = serializers.IntegerField()
    slots = SlotSerializer(many=True)
