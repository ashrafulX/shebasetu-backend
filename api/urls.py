from django.urls import include, path
from djoser.views import UserViewSet
from rest_framework_nested import routers
from rest_framework_simplejwt.views import TokenRefreshView

from analytics.views import AnalyticsViewSet
from api.views import cron, health
from appointment.views import AppointmentViewSet, QueueViewSet
from audit.views import AuditLogViewSet
from billing.views import InvoiceViewSet, TransactionViewSet
from clinic.views import BranchViewSet, ClinicViewSet, DoctorViewSet, LeaveViewSet, ScheduleViewSet
from diagnostic.views import ReportViewSet, TestOrderItemViewSet, TestOrderViewSet, TestViewSet
from notification.views import MessageViewSet, NotificationViewSet
from patient.views import PatientViewSet
from users.views import LoginView, LogoutView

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
router.register('messages', MessageViewSet, basename='messages')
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

auth_urls = [
    path('users/', UserViewSet.as_view({'post': 'create'}), name='user-create'),
    path('users/me/', UserViewSet.as_view({'get': 'me', 'patch': 'me'}), name='user-me'),
    path('users/set_password/', UserViewSet.as_view({'post': 'set_password'}), name='user-set-password'),
    path('jwt/create/', LoginView.as_view(), name='jwt-create'),
    path('jwt/refresh/', TokenRefreshView.as_view(), name='jwt-refresh'),
    path('jwt/blacklist/', LogoutView.as_view(), name='jwt-blacklist'),
]

urlpatterns = [
    path('', include(router.urls)),
    path('', include(clinic_router.urls)),
    path('auth/', include(auth_urls)),
    path('health/', health, name='health'),
    path('cron/', cron, name='cron'),
]
