from django.contrib import admin
from notification.models import Notification, OutboxMessage

# Register your models here.


@admin.register(Notification)
class NotificationAdmin(admin.ModelAdmin):
    list_display = ('patient', 'title', 'kind', 'read_at', 'created_at')
    list_filter = ('kind', 'read_at')
    search_fields = ('patient__full_name', 'title', 'body')
    list_select_related = ('patient',)


@admin.register(OutboxMessage)
class OutboxMessageAdmin(admin.ModelAdmin):
    list_display = ('to', 'branch', 'status', 'attempts', 'sent_at', 'created_at')
    list_filter = ('status', 'branch')
    search_fields = ('to', 'notification__title', 'last_error')
    list_select_related = ('notification__patient', 'branch')
