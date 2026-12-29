from django.contrib import admin
from django.db import transaction
from django.db.models import Model

from audit.services import AuditService


class AuditedWritesMixin:
    """Record who created, changed or deleted a record through a ModelViewSet."""

    def perform_create(self, serializer, **extra):
        with transaction.atomic():
            instance = serializer.save(**extra)
            AuditService.record(self.request.user, f'{instance._meta.model_name}.created', instance)

    def perform_update(self, serializer):
        with transaction.atomic():
            changes = AuditService.diff(serializer.instance, serializer.validated_data)
            instance = serializer.save()
            if changes:
                AuditService.record(
                    self.request.user, f'{instance._meta.model_name}.updated', instance, changes=changes,
                )

    def perform_destroy(self, instance):
        AuditService.delete(self.request.user, instance)


class ReadOnlyAdmin(admin.ModelAdmin):
    """For records that may only change through the services, which enforce the rules and the audit trail."""

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


def _plain(value):
    if value is None:
        return None
    if isinstance(value, Model):
        return str(value.pk)
    if hasattr(value, '__iter__') and not isinstance(value, (str, dict)):
        return ', '.join(sorted(_plain(v) or '' for v in value))
    return str(value)


class AuditedAdminMixin:
    """Record admin panel writes in the same audit log as the API."""

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        changes = {}
        if change:
            changes = {
                name: [_plain(form.initial.get(name)), _plain(form.cleaned_data.get(name))]
                for name in form.changed_data
                if 'password' not in name
            }
        AuditService.record(
            request.user, f'{obj._meta.model_name}.{"updated" if change else "created"}', obj, changes=changes,
        )

    def delete_model(self, request, obj):
        AuditService.delete(request.user, obj)

    def delete_queryset(self, request, queryset):
        with transaction.atomic():
            for obj in queryset:
                AuditService.delete(request.user, obj)
