from rest_framework import serializers

from notification.models import Notification, OutboxMessage


class NotificationSerializer(serializers.ModelSerializer):
    class Meta:
        model = Notification
        fields = ['id', 'title', 'body', 'kind', 'read_at', 'created_at']
        read_only_fields = fields


class OutboxMessageSerializer(serializers.ModelSerializer):
    title = serializers.CharField(source='notification.title', read_only=True)
    patient_name = serializers.CharField(source='notification.patient.full_name', read_only=True)
    branch_name = serializers.CharField(source='branch.name', default=None, read_only=True)

    class Meta:
        model = OutboxMessage
        fields = [
            'id', 'to', 'title', 'patient_name', 'branch', 'branch_name',
            'status', 'attempts', 'next_attempt_at', 'last_error',
            'sent_at', 'created_at',
        ]
        read_only_fields = fields
