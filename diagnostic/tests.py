from datetime import date, time, timedelta

from django.contrib.auth import get_user_model
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from appointment.models import Appointment
from clinic.models import Branch, Clinic, Doctor, DoctorSchedule
from diagnostic.models import Report, Test, TestOrderItem
from notification.models import Notification
from patient.models import Patient

User = get_user_model()


class DiagnosticAndBranchTests(APITestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(
            email='admin@sebasetu.com',
            password='Password123!',
            first_name='Admin',
            last_name='User',
        )
        self.staff = User.objects.create_user(
            email='staff@sebasetu.com',
            password='Password123!',
            first_name='Lab',
            last_name='Staff',
            role=User.STAFF,
        )
        self.doc_user = User.objects.create_user(
            email='dr.kabir@sebasetu.com',
            password='Password123!',
            first_name='Tariq',
            last_name='Kabir',
            role=User.DOCTOR,
        )
        self.other_doc_user = User.objects.create_user(
            email='dr.other@sebasetu.com',
            password='Password123!',
            first_name='Other',
            last_name='Doctor',
            role=User.DOCTOR,
        )
        self.patient_user = User.objects.create_user(
            email='patient@sebasetu.com',
            password='Password123!',
            first_name='Nabil',
            last_name='Ahmed',
            role=User.PATIENT,
        )
        self.other_patient_user = User.objects.create_user(
            email='other.patient@sebasetu.com',
            password='Password123!',
            first_name='Mina',
            last_name='Akter',
            role=User.PATIENT,
        )

        self.clinic = Clinic.objects.create(
            name='SebaSetu Diagnostic',
            code='SS',
            address='Dhaka, Bangladesh',
            phone='01700000000',
        )
        self.dhanmondi = Branch.objects.create(
            clinic=self.clinic,
            name='Dhanmondi',
            code='DHN',
            address='Road 27, Dhanmondi, Dhaka',
            phone='01711000011',
        )
        self.uttara = Branch.objects.create(
            clinic=self.clinic,
            name='Uttara',
            code='UTR',
            address='Sector 7, Uttara, Dhaka',
            phone='01711000022',
        )

        self.doctor = Doctor.objects.create(
            user=self.doc_user,
            clinic=self.clinic,
            branch=self.dhanmondi,
            specialty='Medicine',
            qualification='MBBS, FCPS',
            consultation_fee='800.00',
        )
        self.other_doctor = Doctor.objects.create(
            user=self.other_doc_user,
            clinic=self.clinic,
            branch=self.uttara,
            specialty='Surgery',
            qualification='MBBS, MS',
            consultation_fee='900.00',
        )
        self.schedule = DoctorSchedule.objects.create(
            doctor=self.doctor,
            weekday=0,
            start_time=time(16, 0),
            end_time=time(22, 0),
            slot_minutes=30,
            room='101',
        )

        self.patient = Patient.objects.create(
            user=self.patient_user,
            full_name='Nabil Ahmed',
            phone='01711112222',
            date_of_birth=date(1996, 6, 15),
            gender='M',
            registered_branch=self.dhanmondi,
        )
        self.other_patient = Patient.objects.create(
            user=self.other_patient_user,
            full_name='Mina Akter',
            phone='01711113333',
            date_of_birth=date(1997, 7, 20),
            gender='F',
            registered_branch=self.uttara,
        )

        self.cbc = Test.objects.create(
            code='CBC',
            name='Complete Blood Count',
            category='Hematology',
            sample_type='Blood',
            price='500.00',
            turnaround_hours=12,
            parameters=[
                {'name': 'Hemoglobin', 'unit': 'g/dL', 'low': 13, 'high': 17},
                {'name': 'WBC', 'unit': '10^9/L', 'low': 4, 'high': 11},
            ],
        )
        self.glucose = Test.objects.create(
            code='FBS',
            name='Fasting Blood Sugar',
            category='Biochemistry',
            sample_type='Blood',
            price='300.00',
            turnaround_hours=6,
            parameters=[
                {'name': 'Glucose', 'unit': 'mmol/L', 'low': 3.9, 'high': 6.1},
            ],
        )

    def assertNoDuplicateQueries(self, queries):
        sql_list = [q['sql'] for q in queries]
        duplicates = [sql for sql in set(sql_list) if sql_list.count(sql) > 1]
        self.assertEqual(duplicates, [], f'Duplicate SQL queries detected: {duplicates}')

    def test_clinic_branches_list_and_nested_endpoint_optimized(self):
        with CaptureQueriesContext(connection) as ctx:
            res = self.client.get('/api/v1/branches/')
            self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertEqual(len(res.data['results']), 2)
        self.assertLessEqual(len(ctx), 2)
        self.assertNoDuplicateQueries(ctx)

        with CaptureQueriesContext(connection) as ctx:
            nested = self.client.get(f'/api/v1/clinics/{self.clinic.id}/branches/')
            self.assertEqual(nested.status_code, status.HTTP_200_OK)
        names = {b['name'] for b in nested.data['results']}
        self.assertEqual(names, {'Dhanmondi', 'Uttara'})
        self.assertLessEqual(len(ctx), 2)
        self.assertNoDuplicateQueries(ctx)

    def test_full_test_workflow_notifies_patient_when_report_is_ready_to_collect(self):
        # Staff creates test order at Dhanmondi branch
        self.client.force_authenticate(user=self.staff)
        order_res = self.client.post('/api/v1/test-orders/', {
            'patient': self.patient.id,
            'branch': self.dhanmondi.id,
            'test_ids': [self.cbc.id],
        }, format='json')
        self.assertEqual(order_res.status_code, status.HTTP_201_CREATED)
        self.assertEqual(order_res.data['branch_name'], 'Dhanmondi')
        item_id = order_res.data['items'][0]['id']

        # Collect sample -> generates branch code sample label
        collect_res = self.client.post(f'/api/v1/test-items/{item_id}/collect/')
        self.assertEqual(collect_res.status_code, status.HTTP_200_OK)
        self.assertEqual(collect_res.data['status'], TestOrderItem.COLLECTED)
        self.assertTrue(collect_res.data['sample_code'].startswith('DHN-'))

        # Start lab testing
        start_res = self.client.post(f'/api/v1/test-items/{item_id}/start/')
        self.assertEqual(start_res.status_code, status.HTTP_200_OK)
        self.assertEqual(start_res.data['status'], TestOrderItem.IN_PROGRESS)

        # Invalid numeric value rejected with 400
        bad_res = self.client.post(f'/api/v1/test-items/{item_id}/release_report/', {
            'values': {'Hemoglobin': 'abc', 'WBC': '7.2'},
        }, format='json')
        self.assertEqual(bad_res.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(bad_res.data['code'], 'invalid_results')

        # Release valid report -> flags LOW hemoglobin, marks READY, sends ready-to-collect notification
        release_res = self.client.post(f'/api/v1/test-items/{item_id}/release_report/', {
            'values': {'Hemoglobin': '11.5', 'WBC': '7.2'},
            'remarks': 'Mild anemia noted.',
        }, format='json')
        self.assertEqual(release_res.status_code, status.HTTP_200_OK)
        self.assertEqual(release_res.data['status'], TestOrderItem.READY)
        self.assertEqual(release_res.data['latest_report']['status'], Report.READY)

        # Patient receives URGENT notification that report is ready for collection at Dhanmondi
        self.client.force_authenticate(user=self.patient_user)
        notifs = self.client.get('/api/v1/notifications/').data['results']
        ready_notif = next((n for n in notifs if 'ready' in n['title'].lower()), None)
        self.assertIsNotNone(ready_notif)
        self.assertIn('Dhanmondi', ready_notif['body'])
        self.assertIn('collect', ready_notif['body'].lower())
        self.assertEqual(ready_notif['kind'], Notification.URGENT)

        # Patient can view the released report directly and abnormal_count == 1
        reports_res = self.client.get('/api/v1/reports/')
        self.assertEqual(reports_res.status_code, status.HTTP_200_OK)
        self.assertEqual(len(reports_res.data['results']), 1)
        report = reports_res.data['results'][0]
        self.assertEqual(report['branch_name'], 'Dhanmondi')
        self.assertEqual(report['abnormal_count'], 1)

        # Staff marks report delivered when collected
        self.client.force_authenticate(user=self.staff)
        deliver_res = self.client.post(f'/api/v1/test-items/{item_id}/deliver/')
        self.assertEqual(deliver_res.status_code, status.HTTP_200_OK)
        self.assertEqual(deliver_res.data['status'], TestOrderItem.DELIVERED)

    def test_patient_profile_history_shows_all_previous_reports_across_branches_optimized(self):
        # Create an appointment so treating doctor can view history too
        Appointment.objects.create(
            patient=self.patient,
            doctor=self.doctor,
            clinic=self.clinic,
            schedule=self.schedule,
            date=timezone.localdate() + timedelta(days=2),
            start_time=time(16, 0),
            serial=1,
            booked_by=self.patient_user,
        )

        # Order & release one test at Dhanmondi and one test at Uttara
        self.client.force_authenticate(user=self.staff)
        for branch, test_obj, values in (
            (self.dhanmondi, self.cbc, {'Hemoglobin': '14.2', 'WBC': '6.5'}),
            (self.uttara, self.glucose, {'Glucose': '5.4'}),
        ):
            o = self.client.post('/api/v1/test-orders/', {
                'patient': self.patient.id,
                'branch': branch.id,
                'test_ids': [test_obj.id],
            }, format='json')
            item_id = o.data['items'][0]['id']
            self.client.post(f'/api/v1/test-items/{item_id}/collect/')
            self.client.post(f'/api/v1/test-items/{item_id}/start/')
            self.client.post(f'/api/v1/test-items/{item_id}/release_report/', {
                'values': values,
                'remarks': f'Done at {branch.name}',
            }, format='json')

        # Patient checks their own profile history -> sees reports from BOTH branches in <= 3 queries
        self.client.force_authenticate(user=self.patient_user)
        with CaptureQueriesContext(connection) as ctx:
            history_res = self.client.get(f'/api/v1/patients/{self.patient.id}/history/')
            self.assertEqual(history_res.status_code, status.HTTP_200_OK)
        self.assertLessEqual(len(ctx), 3)
        self.assertNoDuplicateQueries(ctx)
        self.assertEqual(len(history_res.data['reports']), 2)
        self.assertEqual(len(history_res.data['appointments']), 1)
        report_branches = {r['branch_name'] for r in history_res.data['reports']}
        self.assertEqual(report_branches, {'Dhanmondi', 'Uttara'})

        # Treating doctor CAN view this patient's history
        self.client.force_authenticate(user=self.doc_user)
        doc_history = self.client.get(f'/api/v1/patients/{self.patient.id}/history/')
        self.assertEqual(doc_history.status_code, status.HTTP_200_OK)
        self.assertEqual(len(doc_history.data['reports']), 2)

        # Unrelated patient and unrelated doctor CANNOT view this patient's history or reports
        self.client.force_authenticate(user=self.other_patient_user)
        self.assertEqual(
            self.client.get(f'/api/v1/patients/{self.patient.id}/history/').status_code,
            status.HTTP_404_NOT_FOUND,
        )
        self.assertEqual(len(self.client.get('/api/v1/reports/').data['results']), 0)

        self.client.force_authenticate(user=self.other_doc_user)
        self.assertEqual(
            self.client.get(f'/api/v1/patients/{self.patient.id}/history/').status_code,
            status.HTTP_404_NOT_FOUND,
        )

    def test_diagnostic_list_endpoints_have_constant_queries_and_no_duplicates(self):
        self.client.force_authenticate(user=self.staff)
        for _ in range(3):
            o = self.client.post('/api/v1/test-orders/', {
                'patient': self.patient.id,
                'branch': self.dhanmondi.id,
                'test_ids': [self.cbc.id, self.glucose.id],
            }, format='json')
            item_id = o.data['items'][0]['id']
            self.client.post(f'/api/v1/test-items/{item_id}/collect/')
            self.client.post(f'/api/v1/test-items/{item_id}/start/')
            self.client.post(f'/api/v1/test-items/{item_id}/release_report/', {
                'values': {'Hemoglobin': '14.0', 'WBC': '7.0'},
            }, format='json')

        for url, max_q in (
            ('/api/v1/tests/', 2),
            ('/api/v1/test-orders/', 4),
            ('/api/v1/test-items/', 3),
            ('/api/v1/reports/', 2),
        ):
            with CaptureQueriesContext(connection) as ctx:
                res = self.client.get(url)
                self.assertEqual(res.status_code, status.HTTP_200_OK, url)
            self.assertLessEqual(len(ctx), max_q, f'{url} ran {len(ctx)} queries')
            self.assertNoDuplicateQueries(ctx)

    def test_diagnostic_rbac_blocks_patient_from_lab_actions(self):
        self.client.force_authenticate(user=self.staff)
        order = self.client.post('/api/v1/test-orders/', {
            'patient': self.patient.id,
            'branch': self.dhanmondi.id,
            'test_ids': [self.cbc.id],
        }, format='json')
        item_id = order.data['items'][0]['id']

        self.client.force_authenticate(user=self.patient_user)
        self.assertEqual(
            self.client.post('/api/v1/test-orders/', {
                'patient': self.patient.id,
                'branch': self.dhanmondi.id,
                'test_ids': [self.cbc.id],
            }, format='json').status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(
            self.client.post(f'/api/v1/test-items/{item_id}/collect/').status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(
            self.client.post(f'/api/v1/test-items/{item_id}/release_report/', {
                'values': {'Hemoglobin': '14.0', 'WBC': '7.0'},
            }, format='json').status_code,
            status.HTTP_403_FORBIDDEN,
        )
