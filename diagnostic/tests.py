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
            first_name='Front',
            last_name='Desk',
            role=User.STAFF,
        )
        self.lab_tech = User.objects.create_user(
            email='labtech@sebasetu.com',
            password='Password123!',
            first_name='Hasan',
            last_name='LabTech',
            role=User.LAB_TECH,
        )
        self.pathologist = User.objects.create_user(
            email='pathologist@sebasetu.com',
            password='Password123!',
            first_name='Dr. Rafiq',
            last_name='Pathologist',
            role=User.PATHOLOGIST,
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

    def _run_to_approved(self, branch, test_obj, values, remarks=''):
        self.client.force_authenticate(user=self.staff)
        order_res = self.client.post('/api/test-orders/', {
            'patient': self.patient.id,
            'branch': branch.id,
            'test_ids': [test_obj.id],
        }, format='json')
        self.assertEqual(order_res.status_code, status.HTTP_201_CREATED)
        item_id = order_res.data['items'][0]['id']

        self.client.force_authenticate(user=self.lab_tech)
        c = self.client.post(f'/api/test-items/{item_id}/collect/', {'version': 1}, format='json')
        self.assertEqual(c.status_code, status.HTTP_200_OK)
        s = self.client.post(f'/api/test-items/{item_id}/start/', {'version': c.data['version']}, format='json')
        self.assertEqual(s.status_code, status.HTTP_200_OK)
        sub = self.client.post(f'/api/test-items/{item_id}/submit/', {
            'version': s.data['version'],
            'values': values,
            'remarks': remarks,
        }, format='json')
        self.assertEqual(sub.status_code, status.HTTP_200_OK)

        self.client.force_authenticate(user=self.pathologist)
        app = self.client.post(f'/api/test-items/{item_id}/approve/', {'version': sub.data['version']}, format='json')
        self.assertEqual(app.status_code, status.HTTP_200_OK)
        return item_id, app.data

    def test_clinic_branches_list_and_nested_endpoint_optimized(self):
        with CaptureQueriesContext(connection) as ctx:
            res = self.client.get('/api/branches/')
            self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertEqual(len(res.data['results']), 2)
        self.assertLessEqual(len(ctx), 2)
        self.assertNoDuplicateQueries(ctx)

        with CaptureQueriesContext(connection) as ctx:
            nested = self.client.get(f'/api/clinics/{self.clinic.id}/branches/')
            self.assertEqual(nested.status_code, status.HTTP_200_OK)
        names = {b['name'] for b in nested.data['results']}
        self.assertEqual(names, {'Dhanmondi', 'Uttara'})
        self.assertLessEqual(len(ctx), 2)
        self.assertNoDuplicateQueries(ctx)

    def test_sample_collection_lab_review_approval_and_ready_notification(self):
        # 1. Front desk orders test at Dhanmondi branch
        self.client.force_authenticate(user=self.staff)
        order_res = self.client.post('/api/test-orders/', {
            'patient': self.patient.id,
            'branch': self.dhanmondi.id,
            'test_ids': [self.cbc.id],
        }, format='json')
        self.assertEqual(order_res.status_code, status.HTTP_201_CREATED)
        item_id = order_res.data['items'][0]['id']

        # 2. Lab technician collects sample -> DHN-xxxxxx-1
        self.client.force_authenticate(user=self.lab_tech)
        collect_res = self.client.post(f'/api/test-items/{item_id}/collect/', {'version': 1}, format='json')
        self.assertEqual(collect_res.status_code, status.HTTP_200_OK)
        self.assertEqual(collect_res.data['status'], TestOrderItem.COLLECTED)
        self.assertTrue(collect_res.data['sample_code'].startswith('DHN-'))
        self.assertTrue(collect_res.data['sample_code'].endswith('-1'))

        # Stale version returns 409 version_conflict
        stale_res = self.client.post(f'/api/test-items/{item_id}/start/', {'version': 1}, format='json')
        self.assertEqual(stale_res.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(stale_res.data['code'], 'version_conflict')

        # 3. Lab technician starts & claims the sample (assigned_to tracked)
        start_res = self.client.post(
            f'/api/test-items/{item_id}/start/',
            {'version': collect_res.data['version']},
            format='json',
        )
        self.assertEqual(start_res.status_code, status.HTTP_200_OK)
        self.assertEqual(start_res.data['status'], TestOrderItem.IN_PROGRESS)
        self.assertEqual(start_res.data['assigned_to_name'], 'Hasan LabTech')
        self.assertEqual([p['name'] for p in start_res.data['parameters']], ['Hemoglobin', 'WBC'])

        # 4. Invalid result values rejected with 400
        bad_res = self.client.post(f'/api/test-items/{item_id}/submit/', {
            'version': start_res.data['version'],
            'values': {'Hemoglobin': 'abc', 'WBC': '7.2'},
        }, format='json')
        self.assertEqual(bad_res.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(bad_res.data['code'], 'invalid_results')

        # 5. Lab technician submits results -> IN_REVIEW (NOT visible to patient yet!)
        submit_res = self.client.post(f'/api/test-items/{item_id}/submit/', {
            'version': start_res.data['version'],
            'values': {'Hemoglobin': '11.5', 'WBC': '7.2'},
            'remarks': 'Mild anemia noted.',
        }, format='json')
        self.assertEqual(submit_res.status_code, status.HTTP_200_OK)
        self.assertEqual(submit_res.data['status'], TestOrderItem.IN_REVIEW)
        self.assertEqual(submit_res.data['latest_report']['status'], Report.SUBMITTED)

        self.client.force_authenticate(user=self.patient_user)
        self.assertEqual(len(self.client.get('/api/reports/').data['results']), 0)

        # 6. Pathologist approves & releases report -> READY + URGENT notification
        self.client.force_authenticate(user=self.pathologist)
        approve_res = self.client.post(
            f'/api/test-items/{item_id}/approve/',
            {'version': submit_res.data['version']},
            format='json',
        )
        self.assertEqual(approve_res.status_code, status.HTTP_200_OK)
        self.assertEqual(approve_res.data['status'], TestOrderItem.READY)
        self.assertEqual(approve_res.data['latest_report']['status'], Report.READY)
        self.assertEqual(approve_res.data['latest_report']['reviewed_by_name'], 'Dr. Rafiq Pathologist')

        # 7. Patient sees ready-to-collect notification & approved report
        self.client.force_authenticate(user=self.patient_user)
        notifs = self.client.get('/api/notifications/').data['results']
        ready_notif = next((n for n in notifs if 'ready' in n['title'].lower()), None)
        self.assertIsNotNone(ready_notif)
        self.assertIn('Dhanmondi', ready_notif['body'])
        self.assertIn('collect', ready_notif['body'].lower())
        self.assertEqual(ready_notif['kind'], Notification.URGENT)

        reports_res = self.client.get('/api/reports/')
        self.assertEqual(len(reports_res.data['results']), 1)
        self.assertEqual(reports_res.data['results'][0]['abnormal_count'], 1)

        # 8. Front desk delivers report
        self.client.force_authenticate(user=self.staff)
        deliver_res = self.client.post(
            f'/api/test-items/{item_id}/deliver/',
            {'version': approve_res.data['version']},
            format='json',
        )
        self.assertEqual(deliver_res.status_code, status.HTTP_200_OK)
        self.assertEqual(deliver_res.data['status'], TestOrderItem.DELIVERED)

        # 9. Individual sample progress timeline captures every transition in <= 2 queries
        self.client.force_authenticate(user=self.lab_tech)
        with CaptureQueriesContext(connection) as ctx:
            tl = self.client.get(f'/api/test-items/{item_id}/timeline/')
            self.assertEqual(tl.status_code, status.HTTP_200_OK)
        self.assertLessEqual(len(ctx), 2)
        self.assertNoDuplicateQueries(ctx)
        statuses = [entry['to_status'] for entry in tl.data]
        self.assertEqual(
            statuses,
            [
                TestOrderItem.ORDERED,
                TestOrderItem.COLLECTED,
                TestOrderItem.IN_PROGRESS,
                TestOrderItem.IN_REVIEW,
                TestOrderItem.READY,
                TestOrderItem.DELIVERED,
            ],
        )

    def test_sample_rejection_recollection_send_back_amend_and_four_eyes_rule(self):
        self.client.force_authenticate(user=self.staff)
        order = self.client.post('/api/test-orders/', {
            'patient': self.patient.id,
            'branch': self.dhanmondi.id,
            'test_ids': [self.glucose.id],
        }, format='json')
        item_id = order.data['items'][0]['id']

        # Collect (-1), then reject sample -> returns to ORDERED and notifies patient
        self.client.force_authenticate(user=self.lab_tech)
        c1 = self.client.post(f'/api/test-items/{item_id}/collect/', {'version': 1}, format='json')
        self.assertTrue(c1.data['sample_code'].endswith('-1'))

        rej = self.client.post(f'/api/test-items/{item_id}/reject_sample/', {
            'version': c1.data['version'],
            'reason': 'Hemolyzed blood sample',
        }, format='json')
        self.assertEqual(rej.status_code, status.HTTP_200_OK)
        self.assertEqual(rej.data['status'], TestOrderItem.ORDERED)
        self.assertIsNone(rej.data['assigned_to_name'])

        # Patient got URGENT "New Sample Required" notification
        self.client.force_authenticate(user=self.patient_user)
        notifs = self.client.get('/api/notifications/').data['results']
        self.assertTrue(any('sample' in n['title'].lower() and n['kind'] == Notification.URGENT for n in notifs))

        # Re-collect bumps sample code suffix to -2
        self.client.force_authenticate(user=self.lab_tech)
        c2 = self.client.post(f'/api/test-items/{item_id}/collect/', {'version': rej.data['version']}, format='json')
        self.assertTrue(c2.data['sample_code'].endswith('-2'))
        st = self.client.post(f'/api/test-items/{item_id}/start/', {'version': c2.data['version']}, format='json')
        sub1 = self.client.post(f'/api/test-items/{item_id}/submit/', {
            'version': st.data['version'],
            'values': {'Glucose': '5.2'},
        }, format='json')

        # Pathologist sends back for re-check -> RETURNED + IN_PROGRESS
        self.client.force_authenticate(user=self.pathologist)
        back = self.client.post(f'/api/test-items/{item_id}/send_back/', {
            'version': sub1.data['version'],
            'reason': 'Verify calibration',
        }, format='json')
        self.assertEqual(back.status_code, status.HTTP_200_OK)
        self.assertEqual(back.data['status'], TestOrderItem.IN_PROGRESS)
        self.assertEqual(back.data['latest_report']['status'], Report.RETURNED)
        self.assertEqual(back.data['latest_report']['review_note'], 'Verify calibration')

        # Four-eyes rule: Admin who submits results CANNOT approve their own submission!
        self.client.force_authenticate(user=self.admin)
        sub_admin = self.client.post(f'/api/test-items/{item_id}/submit/', {
            'version': back.data['version'],
            'values': {'Glucose': '5.5'},
        }, format='json')
        self.assertEqual(sub_admin.status_code, status.HTTP_200_OK)

        self_approve = self.client.post(f'/api/test-items/{item_id}/approve/', {
            'version': sub_admin.data['version'],
        }, format='json')
        self.assertEqual(self_approve.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(self_approve.data['code'], 'four_eyes')

        # Pathologist (different person) approves v2 -> READY
        self.client.force_authenticate(user=self.pathologist)
        app2 = self.client.post(f'/api/test-items/{item_id}/approve/', {
            'version': sub_admin.data['version'],
        }, format='json')
        self.assertEqual(app2.status_code, status.HTTP_200_OK)
        self.assertEqual(app2.data['latest_report']['version_no'], 2)

        # Pathologist amends released report -> v2 stays visible until v3 approved -> v2 SUPERSEDED, v3 READY
        amend = self.client.post(f'/api/test-items/{item_id}/amend/', {
            'version': app2.data['version'],
            'reason': 'Updated decimal value',
        }, format='json')
        self.assertEqual(amend.status_code, status.HTTP_200_OK)
        self.assertEqual(amend.data['status'], TestOrderItem.IN_PROGRESS)

        self.client.force_authenticate(user=self.lab_tech)
        sub3 = self.client.post(f'/api/test-items/{item_id}/submit/', {
            'version': amend.data['version'],
            'values': {'Glucose': '5.6'},
        }, format='json')

        self.client.force_authenticate(user=self.pathologist)
        app3 = self.client.post(f'/api/test-items/{item_id}/approve/', {
            'version': sub3.data['version'],
        }, format='json')
        self.assertEqual(app3.status_code, status.HTTP_200_OK)
        self.assertEqual(app3.data['latest_report']['version_no'], 3)
        self.assertEqual(Report.objects.filter(item_id=item_id, status=Report.READY).count(), 1)
        self.assertEqual(Report.objects.filter(item_id=item_id, status=Report.SUPERSEDED).count(), 1)

    def test_pending_and_overdue_summary_endpoint_optimized(self):
        self.client.force_authenticate(user=self.staff)
        order = self.client.post('/api/test-orders/', {
            'patient': self.patient.id,
            'branch': self.dhanmondi.id,
            'test_ids': [self.cbc.id, self.glucose.id],
        }, format='json')
        item1_id = order.data['items'][0]['id']

        self.client.force_authenticate(user=self.lab_tech)
        self.client.post(f'/api/test-items/{item1_id}/collect/', {'version': 1}, format='json')
        # Force item1 overdue
        TestOrderItem.objects.filter(pk=item1_id).update(due_at=timezone.now() - timedelta(hours=2))

        with CaptureQueriesContext(connection) as ctx:
            summary = self.client.get('/api/test-items/summary/')
            self.assertEqual(summary.status_code, status.HTTP_200_OK)
        self.assertLessEqual(len(ctx), 2)
        self.assertNoDuplicateQueries(ctx)
        self.assertEqual(summary.data['counts'][TestOrderItem.ORDERED], 1)
        self.assertEqual(summary.data['counts'][TestOrderItem.COLLECTED], 1)
        self.assertEqual(summary.data['pending_total'], 2)
        self.assertEqual(summary.data['overdue'], 1)

        overdue_list = self.client.get('/api/test-items/?overdue=true')
        self.assertEqual(overdue_list.status_code, status.HTTP_200_OK)
        self.assertEqual(len(overdue_list.data['results']), 1)
        self.assertTrue(overdue_list.data['results'][0]['is_overdue'])

    def test_patient_profile_history_shows_all_previous_reports_across_branches_optimized(self):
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

        self._run_to_approved(self.dhanmondi, self.cbc, {'Hemoglobin': '14.2', 'WBC': '6.5'}, 'Done at Dhanmondi')
        self._run_to_approved(self.uttara, self.glucose, {'Glucose': '5.4'}, 'Done at Uttara')

        self.client.force_authenticate(user=self.patient_user)
        with CaptureQueriesContext(connection) as ctx:
            history_res = self.client.get(f'/api/patients/{self.patient.id}/history/')
            self.assertEqual(history_res.status_code, status.HTTP_200_OK)
        self.assertLessEqual(len(ctx), 3)
        self.assertNoDuplicateQueries(ctx)
        self.assertEqual(len(history_res.data['reports']), 2)
        self.assertEqual(len(history_res.data['appointments']), 1)
        self.assertEqual({r['branch_name'] for r in history_res.data['reports']}, {'Dhanmondi', 'Uttara'})
        self.assertEqual({r['branch'] for r in history_res.data['reports']}, {self.dhanmondi.id, self.uttara.id})

        self.client.force_authenticate(user=self.doc_user)
        doc_history = self.client.get(f'/api/patients/{self.patient.id}/history/')
        self.assertEqual(doc_history.status_code, status.HTTP_200_OK)
        self.assertEqual(len(doc_history.data['reports']), 2)

        self.client.force_authenticate(user=self.other_patient_user)
        self.assertEqual(
            self.client.get(f'/api/patients/{self.patient.id}/history/').status_code,
            status.HTTP_404_NOT_FOUND,
        )
        self.assertEqual(len(self.client.get('/api/reports/').data['results']), 0)

        self.client.force_authenticate(user=self.other_doc_user)
        self.assertEqual(
            self.client.get(f'/api/patients/{self.patient.id}/history/').status_code,
            status.HTTP_404_NOT_FOUND,
        )

    def test_diagnostic_list_endpoints_have_constant_queries_and_no_duplicates(self):
        for _ in range(3):
            self._run_to_approved(self.dhanmondi, self.cbc, {'Hemoglobin': '14.0', 'WBC': '7.0'})

        self.client.force_authenticate(user=self.pathologist)
        for url, max_q in (
            ('/api/tests/', 2),
            ('/api/test-orders/', 4),
            ('/api/test-items/', 3),
            ('/api/reports/', 2),
        ):
            with CaptureQueriesContext(connection) as ctx:
                res = self.client.get(url)
                self.assertEqual(res.status_code, status.HTTP_200_OK, url)
            self.assertLessEqual(len(ctx), max_q, f'{url} ran {len(ctx)} queries')
            self.assertNoDuplicateQueries(ctx)

    def test_diagnostic_rbac_separates_patient_lab_tech_and_pathologist(self):
        self.client.force_authenticate(user=self.staff)
        order = self.client.post('/api/test-orders/', {
            'patient': self.patient.id,
            'branch': self.dhanmondi.id,
            'test_ids': [self.cbc.id],
        }, format='json')
        item_id = order.data['items'][0]['id']

        # Patient blocked from ordering or lab actions
        self.client.force_authenticate(user=self.patient_user)
        self.assertEqual(
            self.client.post(f'/api/test-items/{item_id}/collect/').status_code,
            status.HTTP_403_FORBIDDEN,
        )

        # Pathologist cannot collect/start/submit samples
        self.client.force_authenticate(user=self.pathologist)
        self.assertEqual(
            self.client.post(f'/api/test-items/{item_id}/collect/').status_code,
            status.HTTP_403_FORBIDDEN,
        )

        # Lab tech collects, starts, submits — but CANNOT approve or send_back!
        self.client.force_authenticate(user=self.lab_tech)
        c = self.client.post(f'/api/test-items/{item_id}/collect/', {'version': 1}, format='json')
        st = self.client.post(f'/api/test-items/{item_id}/start/', {'version': c.data['version']}, format='json')
        sub = self.client.post(f'/api/test-items/{item_id}/submit/', {
            'version': st.data['version'],
            'values': {'Hemoglobin': '14.0', 'WBC': '7.0'},
        }, format='json')
        self.assertEqual(
            self.client.post(f'/api/test-items/{item_id}/approve/', {'version': sub.data['version']}, format='json').status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(
            self.client.post(f'/api/test-items/{item_id}/send_back/', {
                'version': sub.data['version'],
                'reason': 'Nope',
            }, format='json').status_code,
            status.HTTP_403_FORBIDDEN,
        )
