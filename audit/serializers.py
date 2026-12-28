from rest_framework import serializers

from audit.models import AuditLog


class AuditLogSerializer(serializers.ModelSerializer):
    branch_name = serializers.CharField(source='branch.name', default=None, read_only=True)

    class Meta:
        model = AuditLog
        fields = [
            'id', 'actor_label', 'actor_role', 'action',
            'object_type', 'object_id', 'object_label',
            'branch_name', 'changes', 'reason',
            'ip_address', 'request_id', 'created_at',
        ]
        read_only_fields = fields
