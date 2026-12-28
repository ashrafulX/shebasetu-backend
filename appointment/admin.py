from django.contrib import admin
from appointment.models import Appointment

# Register your models here.


@admin.register(Appointment)
class AppointmentAdmin(admin.ModelAdmin):
    list_display = ('serial', 'patient', 'doctor', 'clinic', 'branch', 'date', 'start_time', 'status')
    list_filter = ('status', 'clinic', 'branch', 'date')
    search_fields = ('patient__full_name', 'patient__phone', 'doctor__user__first_name')
    list_select_related = ('patient', 'doctor__user', 'clinic', 'branch', 'schedule')
