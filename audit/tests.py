from datetime import date, time, timedelta

from django.contrib import admin as django_admin
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import RequestFactory
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from audit.models import AuditLog
from clinic.models import Branch, Clinic, Doctor, DoctorSchedule
from diagnostic.models import Test
from patient.models import Patient

User = get_user_model()


class AuditAndConcurrencyTests(APITestCase):
    def setUp(self):
        self.superuser = User.objects.create_superuser(
            email='super@sebasetu.com',
            password='Password123!',
            first_name='Super',
            last_name='Admin',
        )
        self.staff1 = User.objects.create_user(
            email='staff1@sebasetu.com',
            password='Password123!',
            first_name='Desk',
            last_name='One',
            role=User.STAFF,
            is_staff=True,
        )
        self.staff2 = User.objects.create_user(
            email='staff2@sebasetu.com',
            password='Password123!',
            first_name='Desk',
            last_name='Two',
            role=User.STAFF,
        )
        self.lab_tech = User.objects.create_user(
            email='lab@sebasetu.com',
            password='Password123!',
            first_name='Lab',
            last_name='Tech',
            role=User.LAB_TECH,
        )
        self.pathologist = User.objects.create_user(
            email='path@sebasetu.com',
            password='Password123!',
            first_name='Chief',
            last_name='Pathologist',
            role=User.PATHOLOGIST,
        )
        self.doc_user = User.objects.create_user(
            email='dr.audit@sebasetu.com',
            password='Password123!',
            first_name='Imran',
            last_name='Khan',
            role=User.DOCTOR,
        )
        self.patient_user = User.objects.create_user(
            email='patient@sebasetu.com',
            password='Password123!',
            first_name='Sadia',
            last_name='Akter',
            role=User.PATIENT,
        )

        self.clinic = Clinic.objects.create(
            name='SebaSetu Clinic',
            code='SSC',
            address='Dhaka',
            phone='01700000001',
        )
        self.branch = Branch.objects.create(
            clinic=self.clinic,
            name='Dhanmondi',
            code='DHN',
            address='Road 27',
            phone='01700000002',
        )
        self.doctor = Doctor.objects.create(
            user=self.doc_user,
            clinic=self.clinic,
            branch=self.branch,
            specialty='Medicine',
            qualification='MBBS',
            consultation_fee='700.00',
        )
        self.schedule = DoctorSchedule.objects.create(
            doctor=self.doctor,
            weekday=0,
            start_time=time(16, 0),
            end_time=time(22, 0),
            slot_minutes=30,
        )
        self.patient = Patient.objects.create(
            user=self.patient_user,
            full_name='Sadia Akter',
            phone='01711111111',
            date_of_birth=date(1996, 3, 12),
            gender='F',
            registered_branch=self.branch,
        )
        self.test_cbc = Test.objects.create(
            code='CBC',
            name='Complete Blood Count',
            category='Hematology',
            sample_type='Blood',
            price='500.00',
            parameters=[{'name': 'Hemoglobin', 'unit': 'g/dL', 'low': 12, 'high': 16}],
        )

    def assertNoDuplicateQueries(self, queries):
        sql_list = [q['sql'] for q in queries]
        duplicates = [sql for sql in set(sql_list) if sql_list.count(sql) > 1]
        self.assertEqual(duplicates, [], f'Duplicate SQL queries detected: {duplicates}')

    def test_jwt_login_success_and_failure_recorded_in_audit_log(self):
        fail_res = self.client.post('/api/v1/auth/jwt/create/', {
            'email': 'staff1@sebasetu.com',
            'password': 'WrongPassword!',
        }, format='json')
        self.assertEqual(fail_res.status_code, status.HTTP_401_UNAUTHORIZED)

        ok_res = self.client.post('/api/v1/auth/jwt/create/', {
            'email': 'staff1@sebasetu.com',
            'password': 'Password123!',
        }, format='json')
        self.assertEqual(ok_res.status_code, status.HTTP_200_OK)
        self.assertIn('X-Request-ID', ok_res.headers)

        actions = list(AuditLog.objects.values_list('action', flat=True))
        self.assertIn('auth.login_failed', actions)
        self.assertIn('auth.login', actions)
        login_entry = AuditLog.objects.filter(action='auth.login').first()
        self.assertEqual(login_entry.actor_id, self.staff1.id)
        self.assertEqual(login_entry.actor_role, User.STAFF)
        self.assertTrue(login_entry.request_id)

    def test_django_session_login_and_logout_recorded_in_audit_log(self):
        logged_in = self.client.login(email='super@sebasetu.com', password='Password123!')
        self.assertTrue(logged_in)
        self.client.logout()

        actions = set(AuditLog.objects.values_list('action', flat=True))
        self.assertIn('auth.login', actions)
        self.assertIn('auth.logout', actions)

    def test_simultaneous_patient_edits_prevented_by_version_lock_and_audited_with_diff(self):
        # Both staff1 and staff2 read patient at version=1
        self.client.force_authenticate(user=self.staff1)
        first_edit = self.client.patch(f'/api/v1/patients/{self.patient.id}/', {
            'phone': '01722222222',
            'version': 1,
            'reason': 'Patient updated phone number',
        }, format='json')
        self.assertEqual(first_edit.status_code, status.HTTP_200_OK)
        self.assertEqual(first_edit.data['version'], 2)

        # Audit log recorded who changed what and why
        log = AuditLog.objects.filter(action='patient.updated', object_id=str(self.patient.id)).first()
        self.assertIsNotNone(log)
        self.assertEqual(log.actor_id, self.staff1.id)
        self.assertEqual(log.changes['phone'], ['01711111111', '01722222222'])
        self.assertEqual(log.reason, 'Patient updated phone number')

        # Staff2 submits stale version=1 -> 409 version_conflict, phone NOT overwritten
        self.client.force_authenticate(user=self.staff2)
        stale_edit = self.client.patch(f'/api/v1/patients/{self.patient.id}/', {
            'phone': '01799999999',
            'version': 1,
        }, format='json')
        self.assertEqual(stale_edit.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(stale_edit.data['code'], 'version_conflict')

        self.patient.refresh_from_db()
        self.assertEqual(self.patient.phone, '01722222222')
        self.assertEqual(self.patient.version, 2)

    def test_business_actions_recorded_in_audit_log_and_append_only_enforced(self):
        # Order test -> collect -> start -> submit -> approve -> emergency leave
        self.client.force_authenticate(user=self.staff1)
        order = self.client.post('/api/v1/test-orders/', {
            'patient': self.patient.id,
            'branch': self.branch.id,
            'test_ids': [self.test_cbc.id],
        }, format='json')
        item_id = order.data['items'][0]['id']

        self.client.force_authenticate(user=self.lab_tech)
        c = self.client.post(f'/api/v1/test-items/{item_id}/collect/', {'version': 1}, format='json')
        st = self.client.post(f'/api/v1/test-items/{item_id}/start/', {'version': c.data['version']}, format='json')
        sub = self.client.post(f'/api/v1/test-items/{item_id}/submit/', {
            'version': st.data['version'],
            'values': {'Hemoglobin': '13.5'},
        }, format='json')

        self.client.force_authenticate(user=self.pathologist)
        self.client.post(f'/api/v1/test-items/{item_id}/approve/', {'version': sub.data['version']}, format='json')

        self.client.force_authenticate(user=self.doc_user)
        self.client.post('/api/v1/leaves/emergency/', {'reason': 'Urgent surgery'}, format='json')

        actions = set(AuditLog.objects.values_list('action', flat=True))
        for expected in (
            'tests.ordered',
            'sample.collected',
            'sample.in_progress',
            'report.submitted',
            'report.approved',
            'leave.emergency',
        ):
            self.assertIn(expected, actions)

        # Append-only immutability at model level
        entry = AuditLog.objects.first()
        with self.assertRaises(ValueError):
            entry.reason = 'tampered'
            entry.save()
        with self.assertRaises(ValueError):
            entry.delete()

    def test_admin_panel_audit_log_visible_only_to_superuser_and_read_only(self):
        model_admin = django_admin.site._registry[AuditLog]
        factory = RequestFactory()

        su_req = factory.get('/admin/audit/auditlog/')
        su_req.user = self.superuser
        self.assertTrue(model_admin.has_module_permission(su_req))
        self.assertTrue(model_admin.has_view_permission(su_req))
        self.assertFalse(model_admin.has_add_permission(su_req))
        self.assertFalse(model_admin.has_change_permission(su_req))
        self.assertFalse(model_admin.has_delete_permission(su_req))

        staff_req = factory.get('/admin/audit/auditlog/')
        staff_req.user = self.staff1
        self.assertFalse(model_admin.has_module_permission(staff_req))
        self.assertFalse(model_admin.has_view_permission(staff_req))

    def test_audit_log_api_superuser_only_and_optimized(self):
        AuditLog.objects.create(
            actor=self.staff1,
            actor_label='Desk One',
            actor_role=User.STAFF,
            action='auth.login',
            object_type='user',
            object_id=str(self.staff1.id),
            object_label=self.staff1.email,
            branch=self.branch,
        )

        for user in (self.patient_user, self.staff1, self.doc_user, self.lab_tech):
            self.client.force_authenticate(user=user)
            self.assertEqual(self.client.get('/api/v1/audit-logs/').status_code, status.HTTP_403_FORBIDDEN)

        self.client.force_authenticate(user=self.superuser)
        with CaptureQueriesContext(connection) as ctx:
            res = self.client.get('/api/v1/audit-logs/')
            self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertLessEqual(len(ctx), 2)
        self.assertNoDuplicateQueries(ctx)
        self.assertEqual(len(res.data['results']), 1)
