from django.contrib import admin

from audit.mixins import ReadOnlyAdmin
from patient.models import Patient

# Register your models here.


@admin.register(Patient)
class PatientAdmin(ReadOnlyAdmin):
    list_display = ('mrn', 'full_name', 'phone', 'gender', 'blood_group', 'created_at')
    search_fields = ('full_name', 'phone', 'user__email')
    list_filter = ('gender', 'blood_group')
    list_select_related = ('user',)
