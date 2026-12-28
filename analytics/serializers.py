from datetime import timedelta

from django.utils import timezone
from rest_framework import serializers

from clinic.models import Branch


class AnalyticsQuerySerializer(serializers.Serializer):
    start = serializers.DateField(required=False)
    end = serializers.DateField(required=False)
    branch = serializers.PrimaryKeyRelatedField(
        queryset=Branch.objects.only('id'),
        required=False,
    )

    def validate(self, attrs):
        end = attrs.setdefault('end', timezone.localdate())
        start = attrs.setdefault('start', end - timedelta(days=29))
        if start > end:
            raise serializers.ValidationError('Start date cannot be after end date.')
        if (end - start).days > 366:
            raise serializers.ValidationError('Date range cannot exceed 366 days.')
        return attrs
