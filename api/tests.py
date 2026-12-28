from datetime import date, time, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.management import call_command
from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from appointment.models import Appointment
from audit.models import AuditLog
from billing.models import Invoice
from billing.services import BillingService
from clinic.models import Branch, Clinic, Doctor, DoctorSchedule
from diagnostic.models import Report, Test, TestOrder, TestOrderItem
from notification.models import Notification
from patient.models import Patient

User = get_user_model()


class FailingSmsProvider:
    def send(self, to, body, message_id):
        raise RuntimeError('SMS gateway timeout')


def next_weekday(weekday):
    today = timezone.localdate()
    days_ahead = (weekday - today.weekday()) % 7
    if days_ahead == 0:
        days_ahead = 7
    return today + timedelta(days=days_ahead)


class BackendHardeningTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.today = timezone.localdate()
        self.now = timezone.now()

        self.superuser = User.objects.create_superuser(
            email='super@sebasetu.com',
            password='Password123!',
            first_name='Super',
            last_name='Management',
        )
        self.role_admin = User.objects.create_user(
            email='roleadmin@sebasetu.com',
            password='Password123!',
            first_name='Role',
            last_name='Admin',
            role=User.ADMIN,
        )
        self.clinic = Clinic.objects.create(
            name='SebaSetu Care',
            code='SSC',
            address='Dhaka',
            phone='01700000001',
        )
        self.dhanmondi = Branch.objects.create(
            clinic=self.clinic,
            name='Dhanmondi',
            code='DHN',
            address='Road 27',
            phone='01700000011',
        )
        self.uttara = Branch.objects.create(
            clinic=self.clinic,
            name='Uttara',
            code='UTR',
            address='Sector 7',
            phone='01700000022',
        )

        self.staff_central = User.objects.create_user(
            email='staff@sebasetu.com',
            password='Password123!',
            first_name='Central',
            last_name='Staff',
            role=User.STAFF,
        )
        self.doc_user = User.objects.create_user(
            email='dr.hard@sebasetu.com',
            password='Password123!',
            first_name='Tariq',
            last_name='Ahmed',
            role=User.DOCTOR,
        )
        self.other_doc_user = User.objects.create_user(
            email='dr.other@sebasetu.com',
            password='Password123!',
            first_name='Nusrat',
            last_name='Jahan',
            role=User.DOCTOR,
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
        self.patient_user = User.objects.create_user(
            email='patient@sebasetu.com',
            password='Password123!',
            first_name='Arif',
            last_name='Mia',
            role=User.PATIENT,
        )
        self.unclaimed_user = User.objects.create_user(
            email='walkin.online@sebasetu.com',
            password='Password123!',
            first_name='Walkin',
            last_name='User',
            role=User.PATIENT,
        )

        self.doctor = Doctor.objects.create(
            user=self.doc_user,
            clinic=self.clinic,
            branch=self.dhanmondi,
            specialty='Cardiology',
            qualification='MBBS, MD',
            consultation_fee=Decimal('1000.00'),
        )
        self.other_doctor = Doctor.objects.create(
            user=self.other_doc_user,
            clinic=self.clinic,
            branch=self.uttara,
            specialty='Medicine',
            qualification='MBBS',
            consultation_fee=Decimal('700.00'),
        )

        self.sched_today = DoctorSchedule.objects.create(
            doctor=self.doctor,
            weekday=self.today.weekday(),
            start_time=time(0, 0),
            end_time=time(23, 30),
            slot_minutes=30,
            room='101',
        )
        self.next_mon = next_weekday(0)
        self.next_wed = next_weekday(2)
        self.sched_mon = DoctorSchedule.objects.create(
            doctor=self.doctor,
            weekday=0,
            start_time=time(16, 0),
            end_time=time(20, 0),
            slot_minutes=30,
            room='102',
        )
        self.sched_wed = DoctorSchedule.objects.create(
            doctor=self.doctor,
            weekday=2,
            start_time=time(16, 0),
            end_time=time(20, 0),
            slot_minutes=30,
            room='102',
        )

        self.patient = Patient.objects.create(
            user=self.patient_user,
            full_name='Arif Mia',
            phone='01711111111',
            date_of_birth=date(1995, 5, 10),
            gender='M',
            registered_branch=self.dhanmondi,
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

    def assertNoDuplicateQueries(self, queries):
        sql_list = [q['sql'] for q in queries]
        duplicates = [sql for sql in set(sql_list) if sql_list.count(sql) > 1]
        self.assertEqual(duplicates, [], f'Duplicate SQL queries detected: {duplicates}')

    def test_reschedule_after_doctor_leave_frees_old_slot_and_preserves_appointment(self):
        self.client.force_authenticate(user=self.patient_user)
        booked = self.client.post('/api/v1/appointments/', {
            'schedule': self.sched_mon.id,
            'date': self.next_mon.isoformat(),
            'start_time': '16:00:00',
            'reason': 'Follow-up',
        }, format='json')
        self.assertEqual(booked.status_code, status.HTTP_201_CREATED)
        appt_id = booked.data['id']

        # Doctor takes leave on Monday -> appointment moves to NEEDS_RESCHEDULE
        self.client.force_authenticate(user=self.doc_user)
        self.client.post('/api/v1/leaves/', {
            'start_date': self.next_mon.isoformat(),
            'end_date': self.next_mon.isoformat(),
            'reason': 'Conference',
        }, format='json')

        # Patient reschedules to Wednesday 17:00 (same appointment UUID, no duplicate queries)
        self.client.force_authenticate(user=self.patient_user)
        with CaptureQueriesContext(connection) as ctx:
            moved = self.client.post(f'/api/v1/appointments/{appt_id}/reschedule/', {
                'schedule': self.sched_wed.id,
                'date': self.next_wed.isoformat(),
                'start_time': '17:00:00',
            }, format='json')
            self.assertEqual(moved.status_code, status.HTTP_200_OK)
        self.assertNoDuplicateQueries(ctx)
        self.assertEqual(moved.data['id'], appt_id)
        self.assertEqual(moved.data['status'], Appointment.BOOKED)
        self.assertEqual(moved.data['date'], self.next_wed.isoformat())
        self.assertEqual(moved.data['serial'], 3)
        self.assertTrue(AuditLog.objects.filter(action='appointment.rescheduled').exists())

    def test_doctor_records_consultation_and_visible_in_patient_history_with_phi_audit(self):
        appt = Appointment.objects.create(
            patient=self.patient,
            doctor=self.doctor,
            clinic=self.clinic,
            branch=self.dhanmondi,
            schedule=self.sched_today,
            date=self.today,
            start_time=time(22, 0),
            serial=1,
            status=Appointment.IN_CONSULTATION,
            booked_by=self.patient_user,
        )

        # Patient and other doctor cannot record consultation
        self.client.force_authenticate(user=self.patient_user)
        self.assertEqual(
            self.client.post(f'/api/v1/appointments/{appt.id}/consultation/', {
                'diagnosis': 'Self diagnosis',
            }, format='json').status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.client.force_authenticate(user=self.other_doc_user)
        self.assertEqual(
            self.client.post(f'/api/v1/appointments/{appt.id}/consultation/', {
                'diagnosis': 'Wrong doctor',
            }, format='json').status_code,
            status.HTTP_404_NOT_FOUND,
        )

        # Treating doctor records consultation notes
        self.client.force_authenticate(user=self.doc_user)
        rec = self.client.post(f'/api/v1/appointments/{appt.id}/consultation/', {
            'diagnosis': 'Mild hypertension',
            'prescription': 'Amlodipine 5mg once daily',
            'advice': 'Low sodium diet',
            'follow_up_date': (self.today + timedelta(days=14)).isoformat(),
        }, format='json')
        self.assertEqual(rec.status_code, status.HTTP_201_CREATED)
        self.assertEqual(rec.data['diagnosis'], 'Mild hypertension')

        # Patient history includes consultation in <= 3 queries with zero duplicates
        self.client.force_authenticate(user=self.patient_user)
        with CaptureQueriesContext(connection) as ctx:
            hist = self.client.get(f'/api/v1/patients/{self.patient.id}/history/')
            self.assertEqual(hist.status_code, status.HTTP_200_OK)
        self.assertLessEqual(len(ctx), 3)
        self.assertNoDuplicateQueries(ctx)
        self.assertEqual(hist.data['appointments'][0]['consultation']['diagnosis'], 'Mild hypertension')

        # Doctor reading patient history logs PHI read audit entry
        self.client.force_authenticate(user=self.doc_user)
        doc_hist = self.client.get(f'/api/v1/patients/{self.patient.id}/history/')
        self.assertEqual(doc_hist.status_code, status.HTTP_200_OK)
        self.assertTrue(
            AuditLog.objects.filter(action='patient.history_viewed', actor=self.doc_user).exists()
        )

        # Doctor retrieving an approved report logs report.viewed PHI read audit entry
        order = TestOrder.objects.create(
            patient=self.patient, branch=self.dhanmondi, referred_by=self.doctor, created_by=self.staff_central,
        )
        item = TestOrderItem.objects.create(order=order, test=self.cbc, price=self.cbc.price, status=TestOrderItem.READY)
        rep = Report.objects.create(
            item=item,
            version_no=1,
            status=Report.READY,
            results=[{'name': 'Hemoglobin', 'value': '14.0', 'unit': 'g/dL', 'flag': 'NORMAL'}],
            prepared_by=self.lab_tech,
            reviewed_by=self.pathologist,
            approved_at=self.now,
        )
        rep_res = self.client.get(f'/api/v1/reports/{rep.id}/')
        self.assertEqual(rep_res.status_code, status.HTTP_200_OK)
        self.assertTrue(AuditLog.objects.filter(action='report.viewed', actor=self.doc_user).exists())

    def test_walkin_claim_code_and_duplicate_phone_lookup(self):
        self.client.force_authenticate(user=self.staff_central)
        walkin = self.client.post('/api/v1/patients/', {
            'full_name': 'Kamrul Walkin',
            'phone': '01812345678',
            'date_of_birth': '1992-06-15',
            'gender': 'M',
            'registered_branch': self.dhanmondi.id,
        }, format='json')
        self.assertEqual(walkin.status_code, status.HTTP_201_CREATED)
        pat_id = walkin.data['id']

        # Duplicate phone search normalizes +880 prefix
        dup = self.client.get('/api/v1/patients/duplicates/', {'phone': '+8801812345678'})
        self.assertEqual(dup.status_code, status.HTTP_200_OK)
        self.assertEqual([p['id'] for p in dup.data], [pat_id])

        # Staff issues claim code (stored hashed, never plaintext)
        code_res = self.client.post(f'/api/v1/patients/{pat_id}/claim_code/')
        self.assertEqual(code_res.status_code, status.HTTP_200_OK)
        claim_code = code_res.data['claim_code']
        pat_obj = Patient.objects.get(pk=pat_id)
        self.assertNotEqual(pat_obj.claim_code_hash, claim_code)

        # Online patient with wrong DOB rejected
        self.client.force_authenticate(user=self.unclaimed_user)
        bad_dob = self.client.post('/api/v1/patients/claim/', {
            'claim_code': claim_code,
            'date_of_birth': '1990-01-01',
        }, format='json')
        self.assertEqual(bad_dob.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(bad_dob.data['code'], 'invalid_claim_code')

        # Correct code + DOB links walk-in record to online account and invalidates code
        ok_claim = self.client.post('/api/v1/patients/claim/', {
            'claim_code': claim_code,
            'date_of_birth': '1992-06-15',
        }, format='json')
        self.assertEqual(ok_claim.status_code, status.HTTP_200_OK)
        self.assertEqual(ok_claim.data['id'], pat_id)
        pat_obj.refresh_from_db()
        self.assertEqual(pat_obj.user_id, self.unclaimed_user.id)
        self.assertEqual(pat_obj.claim_code_hash, '')

    def test_realtime_etag_304_and_sse_streams(self):
        appt = Appointment.objects.create(
            patient=self.patient,
            doctor=self.doctor,
            clinic=self.clinic,
            branch=self.dhanmondi,
            schedule=self.sched_today,
            date=self.today,
            start_time=time(22, 0),
            serial=1,
            status=Appointment.CHECKED_IN,
            booked_by=self.patient_user,
        )

        # Public display supports ETag -> 304 Not Modified
        disp1 = self.client.get(f'/api/v1/queues/{self.sched_today.id}/display/')
        self.assertEqual(disp1.status_code, status.HTTP_200_OK)
        self.assertIn('ETag', disp1)
        disp_304 = self.client.get(
            f'/api/v1/queues/{self.sched_today.id}/display/',
            HTTP_IF_NONE_MATCH=disp1['ETag'],
        )
        self.assertEqual(disp_304.status_code, status.HTTP_304_NOT_MODIFIED)

        # Public SSE stream emits queue event without patient name
        sse_pub = self.client.get(f'/api/v1/queues/{self.sched_today.id}/stream/?once=1')
        self.assertEqual(sse_pub.status_code, status.HTTP_200_OK)
        self.assertIn('text/event-stream', sse_pub['Content-Type'])
        pub_body = b''.join(sse_pub.streaming_content).decode('utf-8')
        self.assertIn('event: queue', pub_body)
        self.assertNotIn('Arif Mia', pub_body)

        # Patient live ETag + authenticated SSE stream
        self.client.force_authenticate(user=self.patient_user)
        live1 = self.client.get(f'/api/v1/appointments/{appt.id}/live/')
        self.assertEqual(live1.status_code, status.HTTP_200_OK)
        live_304 = self.client.get(
            f'/api/v1/appointments/{appt.id}/live/',
            HTTP_IF_NONE_MATCH=live1['ETag'],
        )
        self.assertEqual(live_304.status_code, status.HTTP_304_NOT_MODIFIED)

        sse_priv = self.client.get(f'/api/v1/appointments/{appt.id}/stream/?once=1')
        self.assertEqual(sse_priv.status_code, status.HTTP_200_OK)
        priv_body = b''.join(sse_priv.streaming_content).decode('utf-8')
        self.assertIn('event: appointment', priv_body)
        self.assertIn('"my_serial": 1', priv_body)

    def test_outbox_retry_and_scheduled_jobs_idempotency(self):
        from notification.models import OutboxMessage
        from notification.services import NotificationService

        # Failing SMS provider records attempt & error; retry after recovery delivers it
        with override_settings(SMS_PROVIDER='api.tests.FailingSmsProvider'):
            notif = NotificationService.notify(
                patient_id=self.patient.id,
                title='Test Outbox',
                body='Reminder body',
            )
            msg = OutboxMessage.objects.get(notification=notif)
            NotificationService.deliver(msg.pk)
            msg.refresh_from_db()
            self.assertEqual(msg.status, OutboxMessage.PENDING)
            self.assertEqual(msg.attempts, 1)
            self.assertIn('SMS gateway timeout', msg.last_error)

        self.client.force_authenticate(user=self.staff_central)
        retry = self.client.post(f'/api/v1/messages/{msg.pk}/retry/')
        self.assertEqual(retry.status_code, status.HTTP_200_OK)
        self.assertEqual(retry.data['status'], OutboxMessage.SENT)

        # Seed: tomorrow booked appt (reminder), yesterday booked appt (close to NO_SHOW), overdue sample
        tomorrow = self.today + timedelta(days=1)
        yesterday = self.today - timedelta(days=1)
        sched_tom = DoctorSchedule.objects.create(
            doctor=self.doctor, weekday=tomorrow.weekday(), start_time=time(16, 0), end_time=time(18, 0), slot_minutes=30,
        )
        sched_yest = DoctorSchedule.objects.create(
            doctor=self.doctor, weekday=yesterday.weekday(), start_time=time(16, 0), end_time=time(18, 0), slot_minutes=30,
        )
        Appointment.objects.create(
            patient=self.patient, doctor=self.doctor, clinic=self.clinic, branch=self.dhanmondi,
            schedule=sched_tom, date=tomorrow, start_time=time(16, 0), serial=1, booked_by=self.patient_user,
        )
        past_appt = Appointment.objects.create(
            patient=self.patient, doctor=self.doctor, clinic=self.clinic, branch=self.dhanmondi,
            schedule=sched_yest, date=yesterday, start_time=time(16, 0), serial=1, booked_by=self.patient_user,
        )
        order = TestOrder.objects.create(patient=self.patient, branch=self.dhanmondi, created_by=self.staff_central)
        TestOrderItem.objects.create(
            order=order, test=self.cbc, price=self.cbc.price, status=TestOrderItem.IN_PROGRESS,
            sample_code='DHN-999999-1', collected_at=self.now - timedelta(hours=10), due_at=self.now - timedelta(hours=1),
        )

        # Unauthorized cron rejected; Bearer CRON_SECRET runs all jobs idempotently
        self.client.force_authenticate(user=None)
        with override_settings(CRON_SECRET='super-secret-cron-token'):
            self.assertIn(self.client.post('/api/v1/cron/').status_code, (status.HTTP_403_FORBIDDEN, status.HTTP_404_NOT_FOUND))
            r1 = self.client.post('/api/v1/cron/', HTTP_AUTHORIZATION='Bearer super-secret-cron-token')
            self.assertEqual(r1.status_code, status.HTTP_200_OK)
            self.assertEqual(r1.data['reminders'], 1)
            self.assertEqual(r1.data['closed_visits'], 1)
            self.assertEqual(r1.data['overdue_escalations'], 1)

            # Second run is completely idempotent (0 duplicates!)
            r2 = self.client.post('/api/v1/cron/', HTTP_AUTHORIZATION='Bearer super-secret-cron-token')
            self.assertEqual(r2.status_code, status.HTTP_200_OK)
            self.assertEqual(r2.data['reminders'], 0)
            self.assertEqual(r2.data['closed_visits'], 0)
            self.assertEqual(r2.data['overdue_escalations'], 0)

        past_appt.refresh_from_db()
        self.assertEqual(past_appt.status, Appointment.NO_SHOW)

    def test_security_hardening_auth_blacklist_throttle_branch_scope_and_superuser_audit(self):
        # 1. Restricted Djoser surface blocks unaudited DELETE /auth/users/me/
        self.client.force_authenticate(user=self.patient_user)
        self.assertEqual(self.client.delete('/api/v1/auth/users/me/').status_code, status.HTTP_405_METHOD_NOT_ALLOWED)

        # 2. JWT login -> refresh blacklist logout -> refresh rejected + audit logged
        self.client.force_authenticate(user=None)
        login_res = self.client.post('/api/v1/auth/jwt/create/', {
            'email': self.patient_user.email,
            'password': 'Password123!',
        }, format='json')
        self.assertEqual(login_res.status_code, status.HTTP_200_OK)
        refresh_token = login_res.data['refresh']

        logout_res = self.client.post('/api/v1/auth/jwt/blacklist/', {'refresh': refresh_token}, format='json')
        self.assertEqual(logout_res.status_code, status.HTTP_200_OK)
        self.assertTrue(AuditLog.objects.filter(action='auth.logout').exists())

        reuse = self.client.post('/api/v1/auth/jwt/refresh/', {'refresh': refresh_token}, format='json')
        self.assertEqual(reuse.status_code, status.HTTP_401_UNAUTHORIZED)

        # 3. Non-superuser ADMIN role cannot read /api/v1/audit-logs/
        self.client.force_authenticate(user=self.role_admin)
        self.assertEqual(self.client.get('/api/v1/audit-logs/').status_code, status.HTTP_403_FORBIDDEN)

        # 4. Branch-scoped staff sees only their assigned branch's invoices & lab orders
        dhn_staff = User.objects.create_user(
            email='dhn.staff@sebasetu.com',
            password='Password123!',
            role=User.STAFF,
            branch=self.dhanmondi,
        )
        o_dhn = TestOrder.objects.create(patient=self.patient, branch=self.dhanmondi, created_by=self.staff_central)
        i_dhn = TestOrderItem.objects.create(order=o_dhn, test=self.cbc, price=self.cbc.price)
        BillingService.bill_test_order(o_dhn, [i_dhn])

        o_utr = TestOrder.objects.create(patient=self.patient, branch=self.uttara, created_by=self.staff_central)
        i_utr = TestOrderItem.objects.create(order=o_utr, test=self.cbc, price=self.cbc.price)
        BillingService.bill_test_order(o_utr, [i_utr])

        self.client.force_authenticate(user=dhn_staff)
        inv_res = self.client.get('/api/v1/invoices/')
        self.assertEqual(inv_res.status_code, status.HTTP_200_OK)
        self.assertEqual([inv['branch'] for inv in inv_res.data['results']], [self.dhanmondi.id])

        ord_res = self.client.get('/api/v1/test-orders/')
        self.assertEqual([o['branch'] for o in ord_res.data['results']], [self.dhanmondi.id])

        # 5. Login endpoint rate-limited after threshold
        self.client.force_authenticate(user=None)
        cache.clear()
        with override_settings(REST_FRAMEWORK={
            **self.settings_drf(),
            'DEFAULT_THROTTLE_RATES': {'anon': '100/min', 'user': '100/min', 'login': '2/min'},
        }):
            for _ in range(2):
                r = self.client.post('/api/v1/auth/jwt/create/', {
                    'email': self.patient_user.email, 'password': 'Wrong!',
                }, format='json')
                self.assertEqual(r.status_code, status.HTTP_401_UNAUTHORIZED)
            throttled = self.client.post('/api/v1/auth/jwt/create/', {
                'email': self.patient_user.email, 'password': 'Wrong!',
            }, format='json')
            self.assertEqual(throttled.status_code, status.HTTP_429_TOO_MANY_REQUESTS)

    @staticmethod
    def settings_drf():
        from django.conf import settings
        return dict(settings.REST_FRAMEWORK)

    def test_health_endpoint_and_idempotent_seed_demo_command(self):
        res = self.client.get('/api/v1/health/')
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertEqual(res.data['status'], 'ok')
        self.assertEqual(res.data['database'], 'ok')

        call_command('seed_demo')
        first_counts = (Clinic.objects.count(), Branch.objects.count(), Doctor.objects.count(), Test.objects.count())
        call_command('seed_demo')
        second_counts = (Clinic.objects.count(), Branch.objects.count(), Doctor.objects.count(), Test.objects.count())
        self.assertEqual(first_counts, second_counts)
