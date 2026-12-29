from django.contrib import admin

from audit.mixins import AuditedAdminMixin, ReadOnlyAdmin
from diagnostic.models import Report, SampleLog, Test, TestOrder, TestOrderItem

# Register your models here.


@admin.register(Test)
class TestAdmin(AuditedAdminMixin, admin.ModelAdmin):
    list_display = ('code', 'name', 'category', 'sample_type', 'price', 'turnaround_hours', 'is_active')
    list_filter = ('category', 'is_active')
    search_fields = ('code', 'name', 'category')


@admin.register(TestOrder)
class TestOrderAdmin(ReadOnlyAdmin):
    list_display = ('id', 'patient', 'branch', 'referred_by', 'created_at')
    list_filter = ('branch', 'created_at')
    search_fields = ('patient__full_name', 'patient__phone')
    list_select_related = ('patient', 'branch', 'referred_by__user')


@admin.register(TestOrderItem)
class TestOrderItemAdmin(ReadOnlyAdmin):
    list_display = ('test', 'order', 'status', 'sample_code', 'assigned_to', 'collected_at', 'due_at', 'delivered_at')
    list_filter = ('status', 'order__branch')
    search_fields = ('sample_code', 'order__patient__full_name', 'test__name')
    list_select_related = ('test', 'order__patient', 'order__branch', 'assigned_to')


@admin.register(SampleLog)
class SampleLogAdmin(ReadOnlyAdmin):
    list_display = ('item', 'from_status', 'to_status', 'actor', 'created_at')
    list_filter = ('to_status', 'created_at')
    list_select_related = ('item__test', 'actor')


@admin.register(Report)
class ReportAdmin(ReadOnlyAdmin):
    list_display = ('item', 'version_no', 'status', 'prepared_by', 'reviewed_by', 'approved_at')
    list_filter = ('status', 'approved_at')
    list_select_related = ('item__test', 'item__order__patient', 'item__order__branch', 'prepared_by', 'reviewed_by')
