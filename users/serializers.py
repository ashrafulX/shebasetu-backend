from django.contrib.auth import get_user_model
from djoser.serializers import (
    UserCreateSerializer as BaseUserCreateSerializer,
    UserSerializer as BaseUserSerializer,
)
from rest_framework import serializers


class UniqueEmailMixin:
    def validate_email(self, value):
        value = value.strip().lower()
        same = get_user_model().objects.filter(email__iexact=value)
        if self.instance is not None:
            same = same.exclude(pk=self.instance.pk)
        if same.exists():
            raise serializers.ValidationError('An account with this email already exists.')
        return value


class UserCreateSerializer(UniqueEmailMixin, BaseUserCreateSerializer):
    class Meta(BaseUserCreateSerializer.Meta):
        fields = [
            'id', 'email', 'password', 'first_name',
            'last_name', 'address', 'phone_number',
        ]


class UserSerializer(UniqueEmailMixin, BaseUserSerializer):
    branch_name = serializers.CharField(source='branch.name', default=None, read_only=True)
    doctor_id = serializers.IntegerField(source='doctor.id', default=None, read_only=True)

    class Meta(BaseUserSerializer.Meta):
        ref_name = 'CustomUser'
        fields = [
            'id', 'email', 'first_name',
            'last_name', 'address', 'phone_number', 'role', 'branch',
            'branch_name', 'doctor_id',
        ]
        read_only_fields = ['role', 'branch']
