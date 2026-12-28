from django.urls import include, path
from rest_framework_nested import routers

from analytics.views import AnalyticsViewSet
from appointment.views import AppointmentViewSet, QueueViewSet
from audit.views import AuditLogViewSet
from billing.views import InvoiceViewSet, TransactionViewSet
from clinic.views import BranchViewSet, ClinicViewSet, DoctorViewSet, LeaveViewSet, ScheduleViewSet
from diagnostic.views import ReportViewSet, TestOrderItemViewSet, TestOrderViewSet, TestViewSet
from notification.views import NotificationViewSet
from patient.views import PatientViewSet
from users.views import LoginView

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
router.register('invoices', InvoiceViewSet, basename='invoices')
router.register('transactions', TransactionViewSet, basename='transactions')
router.register('audit-logs', AuditLogViewSet, basename='audit-logs')
router.register('analytics', AnalyticsViewSet, basename='analytics')

clinic_router = routers.NestedDefaultRouter(router, 'clinics', lookup='clinic')
clinic_router.register('branches', BranchViewSet, basename='clinic-branches')
clinic_router.register('doctors', DoctorViewSet, basename='clinic-doctors')

urlpatterns = [
    path('', include(router.urls)),
    path('', include(clinic_router.urls)),
    path('auth/jwt/create/', LoginView.as_view(), name='jwt-create'),
    path('auth/', include('djoser.urls')),
    path('auth/', include('djoser.urls.jwt')),
]
