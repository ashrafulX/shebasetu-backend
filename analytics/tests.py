from datetime import date, time, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from appointment.models import Appointment
from billing.models import Invoice
from billing.services import BillingService
from clinic.models import Branch, Clinic, Doctor, DoctorLeave, DoctorSchedule
from diagnostic.models import Report, Test, TestOrder, TestOrderItem
from patient.models import Patient

User = get_user_model()


class ManagementAnalyticsTests(APITestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.now = timezone.now()

        self.superuser = User.objects.create_superuser(
            email='mgmt@sebasetu.com',
            password='Password123!',
            first_name='Chief',
            last_name='Management',
        )
        self.non_super_admin = User.objects.create_user(
            email='admin_role@sebasetu.com',
            password='Password123!',
            first_name='Role',
            last_name='Admin',
            role=User.ADMIN,
        )
        self.accountant = User.objects.create_user(
            email='accountant@sebasetu.com',
            password='Password123!',
            first_name='Finance',
            last_name='Lead',
            role=User.ACCOUNTANT,
        )
        self.staff = User.objects.create_user(
            email='staff@sebasetu.com',
            password='Password123!',
            first_name='Desk',
            last_name='Staff',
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
        self.doc_a_user = User.objects.create_user(
            email='dr.a@sebasetu.com',
            password='Password123!',
            first_name='Farhana',
            last_name='Rahman',
            role=User.DOCTOR,
        )
        self.doc_b_user = User.objects.create_user(
            email='dr.b@sebasetu.com',
            password='Password123!',
            first_name='Mahmud',
            last_name='Hasan',
            role=User.DOCTOR,
        )
        self.patient_user = User.objects.create_user(
            email='patient@sebasetu.com',
            password='Password123!',
            first_name='Nabila',
            last_name='Islam',
            role=User.PATIENT,
        )

        self.clinic = Clinic.objects.create(
            name='SebaSetu Health',
            code='SSH',
            address='Dhaka',
            phone='01700000001',
        )
        self.dhanmondi = Branch.objects.create(
            clinic=self.clinic,
            name='Dhanmondi',
            code='DHN',
            address='Road 27, Dhanmondi',
            phone='01700000011',
        )
        self.uttara = Branch.objects.create(
            clinic=self.clinic,
            name='Uttara',
            code='UTR',
            address='Sector 7, Uttara',
            phone='01700000022',
        )

        self.doc_a = Doctor.objects.create(
            user=self.doc_a_user,
            clinic=self.clinic,
            branch=self.dhanmondi,
            specialty='Cardiology',
            qualification='MBBS, MD',
            consultation_fee=Decimal('1000.00'),
        )
        self.doc_b = Doctor.objects.create(
            user=self.doc_b_user,
            clinic=self.clinic,
            branch=self.uttara,
            specialty='Medicine',
            qualification='MBBS, FCPS',
            consultation_fee=Decimal('800.00'),
        )

        # Both doctors sit today from 16:00 to 18:00 (4 slots of 30 min each)
        self.sched_a = DoctorSchedule.objects.create(
            doctor=self.doc_a,
            weekday=self.today.weekday(),
            start_time=time(16, 0),
            end_time=time(18, 0),
            slot_minutes=30,
            room='201',
        )
        self.sched_b = DoctorSchedule.objects.create(
            doctor=self.doc_b,
            weekday=self.today.weekday(),
            start_time=time(16, 0),
            end_time=time(18, 0),
            slot_minutes=30,
            room='301',
        )

        # Returning patient registered 40 days ago at Dhanmondi
        self.returning_patient = Patient.objects.create(
            user=self.patient_user,
            full_name='Nabila Islam',
            phone='01711111111',
            date_of_birth=date(1994, 4, 15),
            gender='F',
            registered_branch=self.dhanmondi,
        )
        Patient.objects.filter(pk=self.returning_patient.pk).update(
            created_at=self.now - timedelta(days=40),
        )

        # New patient registered today at Uttara
        self.new_patient = Patient.objects.create(
            full_name='Rakibul Karim',
            phone='01722222222',
            date_of_birth=date(1990, 8, 20),
            gender='M',
            registered_branch=self.uttara,
        )

        self.cbc = Test.objects.create(
            code='CBC',
            name='Complete Blood Count',
            category='Hematology',
            sample_type='Blood',
            price=Decimal('500.00'),
            turnaround_hours=6,
            parameters=[{'name': 'Hemoglobin', 'unit': 'g/dL', 'low': 12, 'high': 16}],
        )
        self.lipid = Test.objects.create(
            code='LIP',
            name='Lipid Profile',
            category='Biochemistry',
            sample_type='Blood',
            price=Decimal('700.00'),
            turnaround_hours=4,
            parameters=[{'name': 'Cholesterol', 'unit': 'mg/dL', 'low': 0, 'high': 200}],
        )

    def _seed_operational_data(self):
        # 1. Completed visit at Dhanmondi with 15-min wait time -> auto-billed 1000.00, paid 600.00 CASH
        appt_done = Appointment.objects.create(
            patient=self.returning_patient,
            doctor=self.doc_a,
            clinic=self.clinic,
            branch=self.dhanmondi,
            schedule=self.sched_a,
            date=self.today,
            start_time=time(16, 0),
            serial=1,
            status=Appointment.COMPLETED,
            checked_in_at=self.now - timedelta(minutes=35),
            called_at=self.now - timedelta(minutes=20),
            completed_at=self.now - timedelta(minutes=5),
            booked_by=self.staff,
        )
        consult_inv = BillingService.bill_appointment(appt_done)
        BillingService.pay(self.staff, consult_inv.pk, Decimal('600.00'), 'CASH', 'ana-pay-0001')

        # 2. No-show & cancelled appointments at Dhanmondi
        Appointment.objects.create(
            patient=self.new_patient,
            doctor=self.doc_a,
            clinic=self.clinic,
            branch=self.dhanmondi,
            schedule=self.sched_a,
            date=self.today,
            start_time=time(16, 30),
            serial=2,
            status=Appointment.NO_SHOW,
            booked_by=self.staff,
        )
        Appointment.objects.create(
            patient=self.returning_patient,
            doctor=self.doc_a,
            clinic=self.clinic,
            branch=self.dhanmondi,
            schedule=self.sched_a,
            date=self.today,
            start_time=time(17, 0),
            serial=3,
            status=Appointment.CANCELLED,
            booked_by=self.staff,
        )

        # 3. Dr. B (Uttara) takes an emergency full-day leave today
        DoctorLeave.objects.create(
            doctor=self.doc_b,
            start_date=self.today,
            end_date=self.today,
            reason='Hospital emergency',
            is_emergency=True,
            created_by=self.doc_b_user,
        )

        # 4. Diagnostic order at Uttara (CBC + Lipid = 1200.00, paid 1200.00 CARD, refunded 100.00 CASH)
        order = TestOrder.objects.create(
            patient=self.new_patient,
            branch=self.uttara,
            created_by=self.staff,
        )
        cbc_item = TestOrderItem.objects.create(
            order=order,
            test=self.cbc,
            price=self.cbc.price,
            status=TestOrderItem.READY,
            sample_code='UTR-000001-1',
            collected_at=self.now - timedelta(hours=3),
            due_at=self.now + timedelta(hours=3),
        )
        lipid_item = TestOrderItem.objects.create(
            order=order,
            test=self.lipid,
            price=self.lipid.price,
            status=TestOrderItem.IN_PROGRESS,
            sample_code='UTR-000002-1',
            collected_at=self.now - timedelta(hours=6),
            due_at=self.now - timedelta(hours=2),
        )
        Report.objects.create(
            item=cbc_item,
            version_no=1,
            status=Report.READY,
            results=[{'name': 'Hemoglobin', 'value': '14.2', 'unit': 'g/dL', 'flag': 'NORMAL'}],
            prepared_by=self.lab_tech,
            reviewed_by=self.pathologist,
            approved_at=self.now - timedelta(hours=1),
        )
        diag_inv = BillingService.bill_test_order(order, [cbc_item, lipid_item])
        BillingService.pay(self.staff, diag_inv.pk, Decimal('1200.00'), 'CARD', 'ana-pay-0002')
        BillingService.refund(
            self.accountant, diag_inv.pk, Decimal('100.00'), 'CASH', 'ana-ref-0001', 'Goodwill adjustment',
        )

    def assertNoDuplicateQueries(self, queries):
        sql_list = [q['sql'] for q in queries]
        duplicates = [sql for sql in set(sql_list) if sql_list.count(sql) > 1]
        self.assertEqual(duplicates, [], f'Duplicate SQL queries detected: {duplicates}')

    def test_only_management_can_access_analytics_reports(self):
        endpoints = [
            '/api/analytics/',
            '/api/analytics/daily-operations/',
            '/api/analytics/patient-activity/',
            '/api/analytics/doctor-availability/',
            '/api/analytics/diagnostic-performance/',
            '/api/analytics/branch-performance/',
        ]

        for url in endpoints:
            self.assertEqual(self.client.get(url).status_code, status.HTTP_401_UNAUTHORIZED)

        for user in (
            self.patient_user,
            self.staff,
            self.doc_a_user,
            self.lab_tech,
            self.pathologist,
            self.accountant,
        ):
            self.client.force_authenticate(user=user)
            for url in endpoints:
                self.assertEqual(
                    self.client.get(url).status_code,
                    status.HTTP_403_FORBIDDEN,
                    f'{user.role} should not access {url}',
                )

        for user in (self.superuser, self.non_super_admin):
            self.client.force_authenticate(user=user)
            for url in endpoints:
                self.assertEqual(self.client.get(url).status_code, status.HTTP_200_OK)

    def test_overview_reports_daily_ops_patients_doctors_diagnostics_and_branches(self):
        self._seed_operational_data()
        self.client.force_authenticate(user=self.superuser)
        start = (self.today - timedelta(days=6)).isoformat()
        end = self.today.isoformat()

        res = self.client.get('/api/analytics/', {'start': start, 'end': end})
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        data = res.data

        # 1. Daily operations
        ops = data['operations']
        self.assertEqual(ops['total_appointments'], 3)
        self.assertEqual(ops['completed'], 1)
        self.assertEqual(ops['no_show'], 1)
        self.assertEqual(ops['cancelled'], 1)
        self.assertEqual(ops['average_wait_minutes'], 15)
        self.assertEqual(len(ops['daily']), 7)
        self.assertEqual(sum(d['visits_completed'] for d in ops['daily']), 1)
        self.assertEqual(sum(Decimal(d['net_revenue']) for d in ops['daily']), Decimal('1700.00'))

        # 2. Patient activity
        patients = data['patients']
        self.assertEqual(patients['total_registered'], 2)
        self.assertEqual(patients['new_registrations'], 1)
        self.assertEqual(patients['active_patients'], 2)
        self.assertEqual(patients['returning_patients'], 1)
        self.assertEqual(patients['total_visits'], 1)  # the no-show and the cancellation are not visits
        self.assertEqual(patients['total_test_orders'], 1)

        # 3. Doctor availability
        doc_summary = data['doctors']['summary']
        self.assertEqual(doc_summary['total_active'], 2)
        self.assertEqual(doc_summary['available_today'], 1)
        self.assertEqual(doc_summary['on_leave_today'], 1)
        self.assertEqual(doc_summary['leaves_in_period'], 1)
        self.assertEqual(doc_summary['emergency_leaves_in_period'], 1)

        by_doc = {d['id']: d for d in data['doctors']['items']}
        doc_a = by_doc[self.doc_a.id]
        self.assertFalse(doc_a['on_leave_today'])
        self.assertEqual(doc_a['scheduled_slots'], 4)
        self.assertEqual(doc_a['leave_slots'], 0)
        self.assertEqual(doc_a['effective_capacity'], 4)
        self.assertEqual(doc_a['booked'], 2)  # COMPLETED + NO_SHOW hold slot; CANCELLED does not
        self.assertEqual(doc_a['completed'], 1)
        self.assertEqual(doc_a['available_slots'], 2)
        self.assertEqual(doc_a['utilisation_percent'], 50.0)

        doc_b = by_doc[self.doc_b.id]
        self.assertTrue(doc_b['on_leave_today'])
        self.assertEqual(doc_b['scheduled_slots'], 4)
        self.assertEqual(doc_b['leave_slots'], 4)
        self.assertEqual(doc_b['effective_capacity'], 0)
        self.assertEqual(doc_b['available_slots'], 0)
        self.assertEqual(doc_b['emergency_leaves'], 1)

        # 4. Diagnostic performance
        diag = data['diagnostics']
        self.assertEqual(diag['orders_count'], 1)
        self.assertEqual(diag['items_ordered'], 2)
        self.assertEqual(diag['overdue'], 1)
        self.assertEqual(diag['in_progress'], 1)
        self.assertEqual(diag['reports_released'], 1)
        self.assertEqual(diag['on_time_reports'], 1)
        self.assertEqual(diag['on_time_rate_percent'], 100.0)
        self.assertEqual(diag['average_turnaround_hours'], 2.0)
        self.assertEqual(len(diag['top_tests']), 2)

        # 5. Finance & branch-wise business performance
        fin = data['finance']['totals']
        self.assertEqual(Decimal(fin['billed_total']), Decimal('2200.00'))
        self.assertEqual(Decimal(fin['collected']), Decimal('1800.00'))
        self.assertEqual(Decimal(fin['refunded']), Decimal('100.00'))
        self.assertEqual(Decimal(fin['net_revenue']), Decimal('1700.00'))
        self.assertEqual(Decimal(fin['outstanding_due']), Decimal('500.00'))  # 400 on consult + 100 refunded on diag

        by_branch = {b['name']: b for b in data['branches']}
        dhn = by_branch['Dhanmondi']
        self.assertEqual(dhn['visits_completed'], 1)
        self.assertEqual(dhn['tests_ordered'], 0)
        self.assertEqual(Decimal(dhn['net_revenue']), Decimal('600.00'))
        self.assertEqual(Decimal(dhn['outstanding_due']), Decimal('400.00'))

        utr = by_branch['Uttara']
        self.assertEqual(utr['visits_completed'], 0)
        self.assertEqual(utr['tests_ordered'], 2)
        self.assertEqual(utr['reports_released'], 1)
        self.assertEqual(utr['overdue_samples'], 1)
        self.assertEqual(Decimal(utr['net_revenue']), Decimal('1100.00'))

    def test_branch_filter_and_query_validation(self):
        self._seed_operational_data()
        self.client.force_authenticate(user=self.superuser)

        # Filter to Uttara branch only
        res = self.client.get('/api/analytics/', {'branch': self.uttara.id})
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertEqual(res.data['operations']['total_appointments'], 0)
        self.assertEqual(res.data['diagnostics']['items_ordered'], 2)
        self.assertEqual([b['name'] for b in res.data['branches']], ['Uttara'])
        self.assertEqual([d['id'] for d in res.data['doctors']['items']], [self.doc_b.id])

        # Validation errors: start > end, range > 366 days, non-existent branch
        self.assertEqual(
            self.client.get('/api/analytics/', {
                'start': self.today.isoformat(),
                'end': (self.today - timedelta(days=1)).isoformat(),
            }).status_code,
            status.HTTP_400_BAD_REQUEST,
        )
        self.assertEqual(
            self.client.get('/api/analytics/', {
                'start': (self.today - timedelta(days=400)).isoformat(),
                'end': self.today.isoformat(),
            }).status_code,
            status.HTTP_400_BAD_REQUEST,
        )
        self.assertEqual(
            self.client.get('/api/analytics/', {'branch': 999999}).status_code,
            status.HTTP_400_BAD_REQUEST,
        )

    def test_focused_report_endpoints_and_query_optimization(self):
        self._seed_operational_data()
        self.client.force_authenticate(user=self.superuser)

        with CaptureQueriesContext(connection) as ctx:
            res = self.client.get('/api/analytics/')
            self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertNoDuplicateQueries(ctx)
        self.assertLessEqual(len(ctx), 20)

        focused = [
            ('/api/analytics/daily-operations/', 6, 'operations'),
            ('/api/analytics/patient-activity/', 5, 'patients'),
            ('/api/analytics/doctor-availability/', 6, 'doctors'),
            ('/api/analytics/diagnostic-performance/', 5, 'diagnostics'),
            ('/api/analytics/branch-performance/', 12, 'branches'),
        ]
        for url, max_queries, key in focused:
            with CaptureQueriesContext(connection) as ctx:
                r = self.client.get(url)
                self.assertEqual(r.status_code, status.HTTP_200_OK)
                self.assertIn(key, r.data)
            self.assertNoDuplicateQueries(ctx)
            self.assertLessEqual(len(ctx), max_queries, f'{url} ran {len(ctx)} queries')

    def _overview(self, **params):
        self.client.force_authenticate(user=self.superuser)
        return self.client.get('/api/analytics/', params).data

    def test_available_today_means_the_doctor_really_sits_today(self):
        summary = self._overview()['doctors']['summary']
        self.assertEqual((summary['available_today'], summary['on_leave_today'], summary['no_session_today']), (2, 0, 0))

        self.sched_a.weekday = (self.today.weekday() + 1) % 7
        self.sched_a.save()
        # Leave for one of the four slots: still available for the rest of the session.
        leave = DoctorLeave.objects.create(
            doctor=self.doc_b, start_date=self.today, end_date=self.today, start_time=time(16, 0),
            end_time=time(16, 30), reason='Meeting', created_by=self.doc_b_user,
        )
        summary = self._overview()['doctors']['summary']
        self.assertEqual((summary['available_today'], summary['on_leave_today'], summary['no_session_today']), (1, 0, 1))
        DoctorLeave.objects.filter(pk=leave.pk).update(end_time=time(18, 0))
        summary = self._overview()['doctors']['summary']
        self.assertEqual((summary['available_today'], summary['on_leave_today'], summary['no_session_today']), (0, 1, 1))

    def test_departed_doctor_closed_branch_and_unassigned_work_stay_in_the_report(self):
        self._seed_operational_data()
        walk_in = Appointment.objects.create(
            patient=self.new_patient, doctor=self.doc_a, clinic=self.clinic, branch=None, schedule=self.sched_a,
            date=self.today, start_time=time(17, 30), serial=4, status=Appointment.COMPLETED,
        )
        Doctor.objects.filter(pk=self.doc_a.pk).update(is_active=False, branch=None)
        self.doc_a.refresh_from_db()
        walk_in.doctor = self.doc_a
        BillingService.bill_appointment(walk_in)
        Branch.objects.filter(pk=self.dhanmondi.pk).update(is_active=False)

        data = self._overview()
        doctor = next(d for d in data['doctors']['items'] if d['id'] == self.doc_a.id)
        self.assertEqual((doctor['is_active'], doctor['completed'], doctor['utilisation_percent']), (False, 2, 100.0))
        self.assertEqual(data['doctors']['summary']['total_active'], 1)
        self.assertEqual({b['name'] for b in data['branches']}, {'Dhanmondi', 'Uttara', 'Unassigned'})
        for total, column in (('billed_total', 'billed_total'), ('net_revenue', 'net_revenue')):
            self.assertEqual(
                sum(Decimal(b[column]) for b in data['branches']), Decimal(data['finance']['totals'][total]),
            )
        self.assertEqual(sum(b['appointments_total'] for b in data['branches']), data['operations']['total_appointments'])
        self.assertEqual([b['name'] for b in self._overview(branch=self.uttara.id)['branches']], ['Uttara'])

    def test_returned_report_is_not_counted_as_an_amendment(self):
        self._seed_operational_data()
        live = Report.objects.get()
        # v1 sent back, v2 approved: one release, no amendment.
        Report.objects.filter(pk=live.pk).update(version_no=2)
        common = {'item': live.item, 'results': [], 'prepared_by': self.lab_tech, 'reviewed_by': self.pathologist}
        Report.objects.create(version_no=1, status=Report.RETURNED, **common)
        diag = self._overview()['diagnostics']
        self.assertEqual((diag['reports_released'], diag['amended_reports'], diag['returned_reports']), (1, 0, 1))

        # v3 corrects the released v2 much later: turnaround and on-time rate keep describing the first release.
        Report.objects.filter(pk=live.pk).update(status=Report.SUPERSEDED)
        Report.objects.create(version_no=3, status=Report.READY, approved_at=self.now + timedelta(minutes=1), **common)
        data = self._overview(end=(self.today + timedelta(days=1)).isoformat())
        diag = data['diagnostics']
        self.assertEqual((diag['reports_released'], diag['amended_reports']), (1, 1))
        self.assertEqual((diag['average_turnaround_hours'], diag['on_time_rate_percent']), (2.0, 100.0))
        self.assertEqual(sum(b['reports_released'] for b in data['branches']), 1)

    def test_daily_tests_add_up_to_the_period_total(self):
        self._seed_operational_data()
        TestOrderItem.objects.filter(test=self.lipid).update(status=TestOrderItem.CANCELLED)
        data = self._overview()
        self.assertEqual(sum(d['tests_ordered'] for d in data['operations']['daily']), 2)
        self.assertEqual(data['diagnostics']['items_ordered'], 2)
        self.assertEqual(data['diagnostics']['items_cancelled'], 1)
