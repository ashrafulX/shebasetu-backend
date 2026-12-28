from django.contrib import admin

from audit.models import AuditLog

# Register your models here.


@admin.register(AuditLog)
class AuditLogAdmin(admin.ModelAdmin):
    list_display = (
        'created_at', 'actor_label', 'actor_role', 'action',
        'object_type', 'object_label', 'branch', 'ip_address', 'reason',
    )
    list_filter = ('action', 'actor_role', 'object_type', 'branch', 'created_at')
    search_fields = ('actor_label', 'object_label', 'object_id', 'action', 'reason', 'ip_address', 'request_id')
    list_select_related = ('actor', 'branch')
    readonly_fields = (
        'actor', 'actor_label', 'actor_role', 'action',
        'object_type', 'object_id', 'object_label', 'branch',
        'changes', 'reason', 'ip_address', 'request_id', 'created_at',
    )

    def has_module_permission(self, request):
        return bool(request.user and request.user.is_superuser)

    def has_view_permission(self, request, obj=None):
        return bool(request.user and request.user.is_superuser)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
