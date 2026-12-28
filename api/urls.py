from django.urls import include, path
from rest_framework_nested import routers

from appointment.views import AppointmentViewSet, QueueViewSet
from clinic.views import BranchViewSet, ClinicViewSet, DoctorViewSet, LeaveViewSet, ScheduleViewSet
from diagnostic.views import ReportViewSet, TestOrderItemViewSet, TestOrderViewSet, TestViewSet
from notification.views import NotificationViewSet
from patient.views import PatientViewSet

router = routers.DefaultRouter()
router.register('clinics', ClinicViewSet, basename='clinics')
router.register('branches', BranchViewSet, basename='branches')
router.register('doctors', DoctorViewSet, basename='doctors')
router.register('schedules', ScheduleViewSet, basename='schedules')
router.register('leaves', LeaveViewSet, basename='leaves')
router.register('patients', PatientViewSet, basename='patients')
router.register('appointments', AppointmentViewSet, basename='appointments')
router.register('queues', QueueViewSet, basename='queues')
router.register('notifications', NotificationViewSet, basename='notifications')
router.register('tests', TestViewSet, basename='tests')
router.register('test-orders', TestOrderViewSet, basename='test-orders')
router.register('test-items', TestOrderItemViewSet, basename='test-items')
router.register('reports', ReportViewSet, basename='reports')

clinic_router = routers.NestedDefaultRouter(router, 'clinics', lookup='clinic')
clinic_router.register('branches', BranchViewSet, basename='clinic-branches')
clinic_router.register('doctors', DoctorViewSet, basename='clinic-doctors')

urlpatterns = [
    path('', include(router.urls)),
    path('', include(clinic_router.urls)),
    path('auth/', include('djoser.urls')),
    path('auth/', include('djoser.urls.jwt')),
]
