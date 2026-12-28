from django.urls import include, path
from rest_framework_nested import routers

from appointment.views import AppointmentViewSet, QueueViewSet
from clinic.views import ClinicViewSet, DoctorViewSet, ScheduleViewSet
from patient.views import PatientViewSet

router = routers.DefaultRouter()
router.register('clinics', ClinicViewSet, basename='clinics')
router.register('doctors', DoctorViewSet, basename='doctors')
router.register('schedules', ScheduleViewSet, basename='schedules')
router.register('patients', PatientViewSet, basename='patients')
router.register('appointments', AppointmentViewSet, basename='appointments')
router.register('queues', QueueViewSet, basename='queues')

clinic_router = routers.NestedDefaultRouter(router, 'clinics', lookup='clinic')
clinic_router.register('doctors', DoctorViewSet, basename='clinic-doctors')

urlpatterns = [
    path('', include(router.urls)),
    path('', include(clinic_router.urls)),
    path('auth/', include('djoser.urls')),
    path('auth/', include('djoser.urls.jwt')),
]
