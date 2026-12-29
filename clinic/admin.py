from django.contrib import admin

from audit.mixins import AuditedAdminMixin, ReadOnlyAdmin
from clinic.models import Branch, Clinic, Doctor, DoctorLeave, DoctorSchedule

# Register your models here.


@admin.register(Clinic)
class ClinicAdmin(AuditedAdminMixin, admin.ModelAdmin):
    list_display = ('name', 'code', 'phone', 'is_active')
    search_fields = ('name', 'code')
    list_filter = ('is_active',)


@admin.register(Branch)
class BranchAdmin(AuditedAdminMixin, admin.ModelAdmin):
    list_display = ('name', 'code', 'clinic', 'phone', 'is_active')
    search_fields = ('name', 'code', 'clinic__name')
    list_filter = ('clinic', 'is_active')
    list_select_related = ('clinic',)


@admin.register(Doctor)
class DoctorAdmin(AuditedAdminMixin, admin.ModelAdmin):
    list_display = ('name', 'clinic', 'branch', 'specialty', 'consultation_fee', 'is_active')
    search_fields = ('user__first_name', 'user__last_name', 'user__email', 'specialty')
    list_filter = ('clinic', 'branch', 'specialty', 'is_active')
    list_select_related = ('user', 'clinic', 'branch')

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == 'user':
            from users.models import User
            kwargs['queryset'] = User.objects.filter(role=User.DOCTOR)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


@admin.register(DoctorSchedule)
class DoctorScheduleAdmin(ReadOnlyAdmin):
    list_display = ('doctor', 'weekday', 'start_time', 'end_time', 'slot_minutes', 'room', 'is_active')
    list_filter = ('weekday', 'is_active')
    list_select_related = ('doctor__user', 'doctor__clinic')


@admin.register(DoctorLeave)
class DoctorLeaveAdmin(ReadOnlyAdmin):
    list_display = ('doctor', 'start_date', 'end_date', 'reason', 'is_emergency', 'is_active')
    list_filter = ('is_emergency', 'is_active', 'start_date')
    list_select_related = ('doctor__user',)
