from django.contrib import admin

from audit.mixins import ReadOnlyAdmin
from appointment.models import Appointment, Consultation

# Register your models here.


@admin.register(Appointment)
class AppointmentAdmin(ReadOnlyAdmin):
    list_display = ('serial', 'patient', 'doctor', 'clinic', 'branch', 'date', 'start_time', 'status')
    list_filter = ('status', 'clinic', 'branch', 'date')
    search_fields = ('patient__full_name', 'patient__phone', 'doctor__user__first_name')
    list_select_related = ('patient', 'doctor__user', 'clinic', 'branch', 'schedule')


@admin.register(Consultation)
class ConsultationAdmin(ReadOnlyAdmin):
    list_display = ('appointment', 'recorded_by', 'follow_up_date', 'created_at')
    search_fields = ('appointment__patient__full_name', 'diagnosis', 'prescription')
    list_select_related = ('appointment__patient', 'appointment__doctor__user', 'recorded_by')
