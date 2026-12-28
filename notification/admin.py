from django.contrib import admin
from notification.models import Notification

# Register your models here.


@admin.register(Notification)
class NotificationAdmin(admin.ModelAdmin):
    list_display = ('patient', 'title', 'kind', 'read_at', 'created_at')
    list_filter = ('kind', 'read_at')
    search_fields = ('patient__full_name', 'title', 'body')
    list_select_related = ('patient',)
