from django.contrib import admin

from billing.models import Invoice, InvoiceItem, Transaction

# Register your models here.


class InvoiceItemInline(admin.TabularInline):
    model = InvoiceItem
    extra = 0
    can_delete = False
    readonly_fields = ('description', 'amount', 'test_item', 'is_cancelled')

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(Invoice)
class InvoiceAdmin(admin.ModelAdmin):
    list_display = ('number', 'patient', 'branch', 'subtotal', 'discount', 'total', 'paid', 'refunded', 'is_void', 'created_at')
    list_filter = ('branch', 'is_void', 'created_at')
    search_fields = ('patient__full_name', 'patient__phone')
    list_select_related = ('patient', 'branch')
    inlines = [InvoiceItemInline]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Transaction)
class TransactionAdmin(admin.ModelAdmin):
    list_display = ('created_at', 'branch', 'invoice', 'type', 'method', 'amount', 'created_by')
    list_filter = ('branch', 'type', 'method', 'created_at')
    search_fields = ('invoice__patient__full_name', 'reference', 'reason')
    list_select_related = ('invoice__patient', 'branch', 'created_by')

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
