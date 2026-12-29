from django.utils import timezone
from rest_framework import serializers

from patient.models import Patient


class PatientSerializer(serializers.ModelSerializer):
    mrn = serializers.CharField(read_only=True)
    user_email = serializers.EmailField(source='user.email', default=None, read_only=True)
    registered_branch_name = serializers.CharField(
        source='registered_branch.name',
        default=None,
        read_only=True,
    )
    phone = serializers.RegexField(
        r'^\+?\d{10,15}$',
        error_messages={'invalid': 'Enter a valid phone number.'},
    )
    version = serializers.IntegerField(required=False)
    reason = serializers.CharField(max_length=300, required=False, allow_blank=True, write_only=True)
    confirm_new = serializers.BooleanField(required=False, write_only=True)

    class Meta:
        model = Patient
        fields = [
            'id', 'mrn', 'user_email', 'full_name', 'phone',
            'date_of_birth', 'gender', 'blood_group',
            'allergies', 'address', 'registered_branch', 'registered_branch_name',
            'version', 'reason', 'confirm_new', 'created_at',
        ]
        read_only_fields = ['created_at']
        validators = []

    def validate_date_of_birth(self, value):
        if value > timezone.localdate():
            raise serializers.ValidationError('Date of birth cannot be in the future.')
        if value.year < 1900:
            raise serializers.ValidationError('Enter a valid year of birth.')
        return value


class ClaimPatientSerializer(serializers.Serializer):
    claim_code = serializers.CharField(max_length=32)
    date_of_birth = serializers.DateField()
