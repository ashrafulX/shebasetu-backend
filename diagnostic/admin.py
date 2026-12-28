from django.contrib import admin
from diagnostic.models import Report, Test, TestOrder, TestOrderItem

# Register your models here.


@admin.register(Test)
class TestAdmin(admin.ModelAdmin):
    list_display = ('code', 'name', 'category', 'sample_type', 'price', 'turnaround_hours', 'is_active')
    list_filter = ('category', 'is_active')
    search_fields = ('code', 'name', 'category')


@admin.register(TestOrder)
class TestOrderAdmin(admin.ModelAdmin):
    list_display = ('id', 'patient', 'branch', 'referred_by', 'created_at')
    list_filter = ('branch', 'created_at')
    search_fields = ('patient__full_name', 'patient__phone')
    list_select_related = ('patient', 'branch', 'referred_by__user')


@admin.register(TestOrderItem)
class TestOrderItemAdmin(admin.ModelAdmin):
    list_display = ('test', 'order', 'status', 'sample_code', 'collected_at', 'delivered_at')
    list_filter = ('status', 'order__branch')
    search_fields = ('sample_code', 'order__patient__full_name', 'test__name')
    list_select_related = ('test', 'order__patient', 'order__branch')


@admin.register(Report)
class ReportAdmin(admin.ModelAdmin):
    list_display = ('item', 'version_no', 'status', 'prepared_by', 'released_at')
    list_filter = ('status', 'released_at')
    list_select_related = ('item__test', 'item__order__patient', 'item__order__branch', 'prepared_by')
