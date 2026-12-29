from rest_framework import serializers
from rest_framework.fields import empty

from clinic.models import STRANDED, Branch, Clinic, Doctor, DoctorLeave, DoctorSchedule


class ClinicSerializer(serializers.ModelSerializer):
    doctor_count = serializers.IntegerField(read_only=True, default=0)

    class Meta:
        model = Clinic
        fields = ['id', 'name', 'code', 'address', 'phone', 'is_active', 'doctor_count', 'created_at']
        read_only_fields = ['is_active', 'created_at']


class BranchSerializer(serializers.ModelSerializer):
    clinic_name = serializers.CharField(source='clinic.name', read_only=True)

    class Meta:
        model = Branch
        fields = ['id', 'clinic', 'clinic_name', 'name', 'code', 'address', 'phone', 'is_active', 'created_at']
        read_only_fields = ['is_active', 'created_at']

    def validate_clinic(self, value):
        if self.instance and self.instance.doctors.exclude(clinic=value).exists():
            raise serializers.ValidationError('This branch has doctors, so it cannot move to another clinic.')
        return value


class DoctorScheduleInlineSerializer(serializers.ModelSerializer):
    weekday_name = serializers.CharField(source='get_weekday_display', read_only=True)

    class Meta:
        model = DoctorSchedule
        fields = ['id', 'weekday', 'weekday_name', 'start_time', 'end_time', 'slot_minutes', 'room']


class DoctorSerializer(serializers.ModelSerializer):
    name = serializers.CharField(read_only=True)
    clinic_name = serializers.CharField(source='clinic.name', read_only=True)
    branch_name = serializers.CharField(source='branch.name', default=None, read_only=True)
    schedules = DoctorScheduleInlineSerializer(many=True, read_only=True)

    class Meta:
        model = Doctor
        fields = [
            'id', 'user', 'name', 'clinic', 'clinic_name', 'branch', 'branch_name',
            'specialty', 'qualification', 'consultation_fee',
            'bio', 'is_active', 'schedules',
        ]
        read_only_fields = ['is_active']

    def validate(self, attrs):
        branch = attrs.get('branch', getattr(self.instance, 'branch', None))
        clinic = attrs.get('clinic', getattr(self.instance, 'clinic', None))
        clinic_id = clinic.pk if clinic else None
        view = self.context.get('view')
        if self.instance is None and view is not None and view.kwargs.get('clinic_pk') is not None:
            # On the nested route the clinic in the URL is the one that gets saved.
            clinic_id = view.kwargs['clinic_pk']
        if branch and str(branch.clinic_id) != str(clinic_id):
            raise serializers.ValidationError({'branch': 'This branch does not belong to the selected clinic.'})
        if self.instance and 'branch' in attrs and self.instance.would_strand_patients(branch.pk if branch else None):
            raise serializers.ValidationError({'branch': STRANDED})
        return attrs


class OptionalBooleanField(serializers.BooleanField):
    # HTML forms omit unticked boxes and DRF reads that as False, which would close a session by accident.
    default_empty_html = empty


class ScheduleSerializer(serializers.ModelSerializer):
    doctor_name = serializers.CharField(source='doctor.name', read_only=True)
    clinic_name = serializers.CharField(source='doctor.clinic.name', read_only=True)
    weekday_name = serializers.CharField(source='get_weekday_display', read_only=True)
    is_active = OptionalBooleanField(required=False)

    class Meta:
        model = DoctorSchedule
        fields = [
            'id', 'doctor', 'doctor_name', 'clinic_name',
            'weekday', 'weekday_name', 'start_time', 'end_time',
            'slot_minutes', 'room', 'is_active',
        ]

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


class LeaveSerializer(serializers.ModelSerializer):
    doctor = serializers.PrimaryKeyRelatedField(queryset=Doctor.objects.all(), required=False)
    doctor_name = serializers.CharField(source='doctor.name', read_only=True)

    class Meta:
        model = DoctorLeave
        fields = [
            'id', 'doctor', 'doctor_name', 'start_date', 'end_date',
            'start_time', 'end_time', 'reason', 'is_emergency', 'is_active', 'created_at',
        ]
        read_only_fields = ['is_emergency', 'is_active', 'created_at']

    def validate(self, attrs):
        if attrs['end_date'] < attrs['start_date']:
            raise serializers.ValidationError({'end_date': 'End date must be on or after start date.'})
        start_time = attrs.get('start_time')
        end_time = attrs.get('end_time')
        if bool(start_time) != bool(end_time):
            raise serializers.ValidationError('Provide both start_time and end_time, or neither for the whole day.')
        if start_time and end_time <= start_time:
            raise serializers.ValidationError({'end_time': 'End time must be after start time.'})
        return attrs


class EmergencyLeaveSerializer(serializers.Serializer):
    doctor = serializers.PrimaryKeyRelatedField(queryset=Doctor.objects.all(), required=False)
    reason = serializers.CharField(max_length=250)
    end_date = serializers.DateField(required=False, allow_null=True)
