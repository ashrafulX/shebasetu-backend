from django.db import transaction

from audit.middleware import request_context
from audit.models import AuditLog


class AuditService:
    @staticmethod
    def record(actor, action, obj=None, changes=None, reason='', branch_id=None, object_type='', object_id='', object_label=''):
        ctx = request_context.get()
        if obj is not None:
            object_type = object_type or obj._meta.model_name
            object_id = object_id or str(obj.pk)
            object_label = object_label or str(obj)[:200]
            if branch_id is None:
                branch_id = getattr(obj, 'branch_id', None) or getattr(obj, 'registered_branch_id', None)

        return AuditLog.objects.create(
            actor=actor,
            actor_label=(actor.get_full_name().strip() or actor.email) if actor else 'System',
            actor_role=getattr(actor, 'role', '') if actor else '',
            action=action,
            object_type=object_type[:40],
            object_id=str(object_id)[:64],
            object_label=object_label[:200],
            branch_id=branch_id,
            changes=changes or {},
            reason=reason or '',
            ip_address=ctx['ip'],
            request_id=ctx['request_id'],
        )

    @staticmethod
    @transaction.atomic
    def delete(actor, obj):
        """Delete a record and leave a trace of what it was."""
        details = {
            'object_type': obj._meta.model_name,
            'object_id': str(obj.pk),
            'object_label': str(obj),
            'branch_id': getattr(obj, 'branch_id', None) or getattr(obj, 'registered_branch_id', None),
        }
        obj.delete()
        AuditService.record(actor, f'{obj._meta.model_name}.deleted', **details)

    @staticmethod
    def diff(instance, new_values):
        changes = {}
        for field, new_val in new_values.items():
            old_val = getattr(instance, field, None)
            if old_val != new_val:
                changes[field] = [
                    None if old_val is None else str(old_val),
                    None if new_val is None else str(new_val),
                ]
        return changes
