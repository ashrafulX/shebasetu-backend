from django.urls import include, path
from rest_framework_nested import routers

from clinic.views import ClinicViewSet, DoctorViewSet, ScheduleViewSet

router = routers.DefaultRouter()
router.register('clinics', ClinicViewSet, basename='clinics')
router.register('doctors', DoctorViewSet, basename='doctors')
router.register('schedules', ScheduleViewSet, basename='schedules')

clinic_router = routers.NestedDefaultRouter(router, 'clinics', lookup='clinic')
clinic_router.register('doctors', DoctorViewSet, basename='clinic-doctors')

urlpatterns = [
    path('', include(router.urls)),
    path('', include(clinic_router.urls)),
    path('auth/', include('djoser.urls')),
    path('auth/', include('djoser.urls.jwt')),
]
