from datetime import date, time, timedelta
from decimal import Decimal

from django.contrib import admin as django_admin
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import connection
from django.test import RequestFactory, override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from appointment.models import Appointment, Consultation
from audit.models import AuditLog
from billing.models import Invoice
from billing.services import BillingService
from clinic.models import Branch, Clinic, Doctor, DoctorLeave, DoctorSchedule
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


class HospitalFixture:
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


class BackendHardeningTests(HospitalFixture, APITestCase):
    def assertNoDuplicateQueries(self, queries):
        sql_list = [q['sql'] for q in queries]
        duplicates = [sql for sql in set(sql_list) if sql_list.count(sql) > 1]
        self.assertEqual(duplicates, [], f'Duplicate SQL queries detected: {duplicates}')

    def test_reschedule_after_doctor_leave_frees_old_slot_and_preserves_appointment(self):
        self.client.force_authenticate(user=self.patient_user)
        booked = self.client.post('/api/appointments/', {
            'schedule': self.sched_mon.id,
            'date': self.next_mon.isoformat(),
            'start_time': '16:00:00',
            'reason': 'Follow-up',
        }, format='json')
        self.assertEqual(booked.status_code, status.HTTP_201_CREATED)
        appt_id = booked.data['id']

        # Doctor takes leave on Monday -> appointment moves to NEEDS_RESCHEDULE
        self.client.force_authenticate(user=self.doc_user)
        self.client.post('/api/leaves/', {
            'start_date': self.next_mon.isoformat(),
            'end_date': self.next_mon.isoformat(),
            'reason': 'Conference',
        }, format='json')

        # Patient reschedules to Wednesday 17:00 (same appointment UUID, no duplicate queries)
        self.client.force_authenticate(user=self.patient_user)
        with CaptureQueriesContext(connection) as ctx:
            moved = self.client.post(f'/api/appointments/{appt_id}/reschedule/', {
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
            self.client.post(f'/api/appointments/{appt.id}/consultation/', {
                'diagnosis': 'Self diagnosis',
            }, format='json').status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.client.force_authenticate(user=self.other_doc_user)
        self.assertEqual(
            self.client.post(f'/api/appointments/{appt.id}/consultation/', {
                'diagnosis': 'Wrong doctor',
            }, format='json').status_code,
            status.HTTP_404_NOT_FOUND,
        )

        # Treating doctor records consultation notes
        self.client.force_authenticate(user=self.doc_user)
        rec = self.client.post(f'/api/appointments/{appt.id}/consultation/', {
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
            hist = self.client.get(f'/api/patients/{self.patient.id}/history/')
            self.assertEqual(hist.status_code, status.HTTP_200_OK)
        self.assertLessEqual(len(ctx), 3)
        self.assertNoDuplicateQueries(ctx)
        self.assertEqual(hist.data['appointments'][0]['consultation']['diagnosis'], 'Mild hypertension')

        # Doctor reading patient history logs PHI read audit entry
        self.client.force_authenticate(user=self.doc_user)
        doc_hist = self.client.get(f'/api/patients/{self.patient.id}/history/')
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
        rep_res = self.client.get(f'/api/reports/{rep.id}/')
        self.assertEqual(rep_res.status_code, status.HTTP_200_OK)
        self.assertTrue(AuditLog.objects.filter(action='report.viewed', actor=self.doc_user).exists())

    def test_walkin_claim_code_and_duplicate_phone_lookup(self):
        self.client.force_authenticate(user=self.staff_central)
        walkin = self.client.post('/api/patients/', {
            'full_name': 'Kamrul Walkin',
            'phone': '01812345678',
            'date_of_birth': '1992-06-15',
            'gender': 'M',
            'registered_branch': self.dhanmondi.id,
        }, format='json')
        self.assertEqual(walkin.status_code, status.HTTP_201_CREATED)
        pat_id = walkin.data['id']

        # Duplicate phone search normalizes +880 prefix
        dup = self.client.get('/api/patients/duplicates/', {'phone': '+8801812345678'})
        self.assertEqual(dup.status_code, status.HTTP_200_OK)
        self.assertEqual([p['id'] for p in dup.data], [pat_id])

        # Staff issues claim code (stored hashed, never plaintext)
        code_res = self.client.post(f'/api/patients/{pat_id}/claim_code/')
        self.assertEqual(code_res.status_code, status.HTTP_200_OK)
        claim_code = code_res.data['claim_code']
        pat_obj = Patient.objects.get(pk=pat_id)
        self.assertNotEqual(pat_obj.claim_code_hash, claim_code)

        # Online patient with wrong DOB rejected
        self.client.force_authenticate(user=self.unclaimed_user)
        bad_dob = self.client.post('/api/patients/claim/', {
            'claim_code': claim_code,
            'date_of_birth': '1990-01-01',
        }, format='json')
        self.assertEqual(bad_dob.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(bad_dob.data['code'], 'invalid_claim_code')

        # Correct code + DOB links walk-in record to online account and invalidates code
        ok_claim = self.client.post('/api/patients/claim/', {
            'claim_code': claim_code,
            'date_of_birth': '1992-06-15',
        }, format='json')
        self.assertEqual(ok_claim.status_code, status.HTTP_200_OK)
        self.assertEqual(ok_claim.data['id'], pat_id)
        pat_obj.refresh_from_db()
        self.assertEqual(pat_obj.user_id, self.unclaimed_user.id)
        self.assertEqual(pat_obj.claim_code_hash, '')

    def test_live_polling_supports_etag_304(self):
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
        disp1 = self.client.get(f'/api/queues/{self.sched_today.id}/display/')
        self.assertEqual(disp1.status_code, status.HTTP_200_OK)
        self.assertIn('ETag', disp1)
        disp_304 = self.client.get(
            f'/api/queues/{self.sched_today.id}/display/',
            HTTP_IF_NONE_MATCH=disp1['ETag'],
        )
        self.assertEqual(disp_304.status_code, status.HTTP_304_NOT_MODIFIED)

        self.assertNotIn('Arif Mia', disp1.content.decode())

        # Patient live view supports ETag too
        self.client.force_authenticate(user=self.patient_user)
        live1 = self.client.get(f'/api/appointments/{appt.id}/live/')
        self.assertEqual(live1.status_code, status.HTTP_200_OK)
        live_304 = self.client.get(
            f'/api/appointments/{appt.id}/live/',
            HTTP_IF_NONE_MATCH=live1['ETag'],
        )
        self.assertEqual(live_304.status_code, status.HTTP_304_NOT_MODIFIED)

    def test_many_messages_are_delivered_with_two_queries(self):
        from notification.models import OutboxMessage
        from notification.services import NotificationService

        with self.captureOnCommitCallbacks(execute=False):
            NotificationService.notify_many([
                {'patient_id': self.patient.id, 'title': f'Message {n}', 'body': 'x'} for n in range(5)
            ])
        ids = list(OutboxMessage.objects.values_list('pk', flat=True))
        with self.assertNumQueries(4):  # savepoint, read, write, release
            self.assertEqual(NotificationService.deliver_many(ids), 5)
        self.assertEqual(NotificationService.deliver_many(ids), 0)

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
        retry = self.client.post(f'/api/messages/{msg.pk}/retry/')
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
            self.assertIn(self.client.post('/api/cron/').status_code, (status.HTTP_403_FORBIDDEN, status.HTTP_404_NOT_FOUND))
            r1 = self.client.post('/api/cron/', HTTP_AUTHORIZATION='Bearer super-secret-cron-token')
            self.assertEqual(r1.status_code, status.HTTP_200_OK)
            self.assertEqual(r1.data['reminders'], 1)
            self.assertEqual(r1.data['closed_visits'], 1)
            self.assertEqual(r1.data['overdue_escalations'], 1)

            # Second run is completely idempotent (0 duplicates!)
            r2 = self.client.post('/api/cron/', HTTP_AUTHORIZATION='Bearer super-secret-cron-token')
            self.assertEqual(r2.status_code, status.HTTP_200_OK)
            self.assertEqual(r2.data['reminders'], 0)
            self.assertEqual(r2.data['closed_visits'], 0)
            self.assertEqual(r2.data['overdue_escalations'], 0)

        past_appt.refresh_from_db()
        self.assertEqual(past_appt.status, Appointment.NO_SHOW)

    def test_security_hardening_auth_blacklist_throttle_branch_scope_and_superuser_audit(self):
        # 1. Restricted Djoser surface blocks unaudited DELETE /auth/users/me/
        self.client.force_authenticate(user=self.patient_user)
        self.assertEqual(self.client.delete('/api/auth/users/me/').status_code, status.HTTP_405_METHOD_NOT_ALLOWED)

        # 2. JWT login -> refresh blacklist logout -> refresh rejected + audit logged
        self.client.force_authenticate(user=None)
        login_res = self.client.post('/api/auth/jwt/create/', {
            'email': self.patient_user.email,
            'password': 'Password123!',
        }, format='json')
        self.assertEqual(login_res.status_code, status.HTTP_200_OK)
        refresh_token = login_res.data['refresh']

        logout_res = self.client.post('/api/auth/jwt/blacklist/', {'refresh': refresh_token}, format='json')
        self.assertEqual(logout_res.status_code, status.HTTP_200_OK)
        self.assertTrue(AuditLog.objects.filter(action='auth.logout').exists())

        reuse = self.client.post('/api/auth/jwt/refresh/', {'refresh': refresh_token}, format='json')
        self.assertEqual(reuse.status_code, status.HTTP_401_UNAUTHORIZED)

        # 3. Non-superuser ADMIN role cannot read /api/audit-logs/
        self.client.force_authenticate(user=self.role_admin)
        self.assertEqual(self.client.get('/api/audit-logs/').status_code, status.HTTP_403_FORBIDDEN)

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
        inv_res = self.client.get('/api/invoices/')
        self.assertEqual(inv_res.status_code, status.HTTP_200_OK)
        self.assertEqual([inv['branch'] for inv in inv_res.data['results']], [self.dhanmondi.id])

        ord_res = self.client.get('/api/test-orders/')
        self.assertEqual([o['branch'] for o in ord_res.data['results']], [self.dhanmondi.id])

        # 5. Login endpoint rate-limited after threshold
        self.client.force_authenticate(user=None)
        cache.clear()
        with override_settings(REST_FRAMEWORK={
            **self.settings_drf(),
            'DEFAULT_THROTTLE_RATES': {'anon': '100/min', 'user': '100/min', 'login': '2/min'},
        }):
            for _ in range(2):
                r = self.client.post('/api/auth/jwt/create/', {
                    'email': self.patient_user.email, 'password': 'Wrong!',
                }, format='json')
                self.assertEqual(r.status_code, status.HTTP_401_UNAUTHORIZED)
            throttled = self.client.post('/api/auth/jwt/create/', {
                'email': self.patient_user.email, 'password': 'Wrong!',
            }, format='json')
            self.assertEqual(throttled.status_code, status.HTTP_429_TOO_MANY_REQUESTS)

    @staticmethod
    def settings_drf():
        from django.conf import settings
        return dict(settings.REST_FRAMEWORK)

    def test_health_endpoint_and_idempotent_seed_demo_command(self):
        res = self.client.get('/api/health/')
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertEqual(res.data['status'], 'ok')
        self.assertEqual(res.data['database'], 'ok')

        call_command('seed_demo')
        first_counts = (Clinic.objects.count(), Branch.objects.count(), Doctor.objects.count(), Test.objects.count())
        call_command('seed_demo')
        second_counts = (Clinic.objects.count(), Branch.objects.count(), Doctor.objects.count(), Test.objects.count())
        self.assertEqual(first_counts, second_counts)


class SafetyRegressionTests(HospitalFixture, APITestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.admin_user = User.objects.create_superuser(email='root@sebasetu.com', password='Password123!')
        self.dhn_staff = self._branch_user('dhn.desk@sebasetu.com', User.STAFF, self.dhanmondi)
        self.utr_staff = self._branch_user('utr.desk@sebasetu.com', User.STAFF, self.uttara)
        self.utr_lab = self._branch_user('utr.lab@sebasetu.com', User.LAB_TECH, self.uttara)

    def _branch_user(self, email, role, branch):
        return User.objects.create_user(
            email=email, password='Password123!', first_name='Branch', last_name='User', role=role, branch=branch,
        )

    def _appointment(self, schedule=None, day=None, start=time(22, 0), serial=1, patient=None, **extra):
        return Appointment.objects.create(
            patient=patient or self.patient, doctor=self.doctor, clinic=self.clinic, branch=self.dhanmondi,
            schedule=schedule or self.sched_today, date=day or self.today, start_time=start, serial=serial, **extra,
        )

    def _patient(self, number):
        return Patient.objects.create(
            full_name=f'Patient {number}', phone=f'0181111110{number}', date_of_birth=date(1990, 1, 1), gender='F',
        )

    # 1. Schedule changes
    def test_schedule_time_change_moves_or_renumbers_booked_patients_and_notifies_them(self):
        DoctorSchedule.objects.filter(pk=self.sched_today.pk).update(is_active=False)
        keep = self._appointment(self.sched_mon, self.next_mon, time(17, 0), 3)
        lost = self._appointment(self.sched_mon, self.next_mon, time(16, 0), 1, patient=self._patient(1))
        same = self._appointment(self.sched_mon, self.next_mon, time(19, 0), 7, patient=self._patient(2))
        self.client.force_authenticate(user=self.admin_user)
        url = f'/api/schedules/{self.sched_mon.id}/'

        res = self.client.patch(url, {'start_time': '16:30', 'slot_minutes': 30}, format='json')
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        for appt in (keep, lost, same):
            appt.refresh_from_db()
        self.assertEqual((keep.status, keep.serial), (Appointment.BOOKED, 2))
        self.assertEqual((same.status, same.serial), (Appointment.BOOKED, 6))
        self.assertEqual(lost.status, Appointment.NEEDS_RESCHEDULE)
        self.assertEqual(set(Notification.objects.filter(user=None).values_list('patient_id', flat=True)), {
            keep.patient_id, lost.patient_id, same.patient_id,
        })

        # A finer grid must not hand out a serial somebody already holds.
        self.client.patch(url, {'slot_minutes': 15}, format='json')
        booked = self.client.post('/api/appointments/', {
            'schedule': self.sched_mon.id, 'date': self.next_mon.isoformat(),
            'start_time': '16:45', 'patient': self._patient(3).id,
        }, format='json')
        self.assertEqual(booked.status_code, status.HTTP_201_CREATED)
        serials = list(
            Appointment.objects.filter(schedule=self.sched_mon, status=Appointment.BOOKED).values_list('serial', flat=True)
        )
        self.assertEqual(len(serials), len(set(serials)))

    def test_moving_or_closing_a_session_displaces_every_booked_patient(self):
        DoctorSchedule.objects.filter(pk=self.sched_today.pk).update(is_active=False)
        monday = self._appointment(self.sched_mon, self.next_mon, time(16, 0), 1)
        wednesday = self._appointment(self.sched_wed, self.next_wed, time(16, 0), 1)
        self.client.force_authenticate(user=self.admin_user)
        moved = self.client.patch(
            f'/api/schedules/{self.sched_mon.id}/',
            {'weekday': 0, 'start_time': '08:00', 'end_time': '10:00'}, format='json',
        )
        closed = self.client.patch(f'/api/schedules/{self.sched_wed.id}/', {'is_active': False}, format='json')
        self.assertEqual((moved.status_code, closed.status_code), (200, 200))
        for appt in (monday, wednesday):
            appt.refresh_from_db()
            self.assertEqual(appt.status, Appointment.NEEDS_RESCHEDULE)
        self.assertEqual(Notification.objects.filter(patient=self.patient, kind=Notification.URGENT).count(), 2)

    def test_running_session_time_cannot_change_but_room_can(self):
        DoctorSchedule.objects.exclude(pk=self.sched_today.pk).update(is_active=False)
        self._appointment(status=Appointment.CHECKED_IN)
        self.client.force_authenticate(user=self.admin_user)
        url = f'/api/schedules/{self.sched_today.id}/'
        blocked = self.client.patch(url, {'slot_minutes': 15}, format='json')
        self.assertEqual((blocked.status_code, blocked.data['code']), (409, 'session_in_progress'))
        self.assertEqual(self.client.patch(url, {'room': '999'}, format='json').status_code, 200)
        other = self.client.patch(url, {'doctor': self.other_doctor.id}, format='json')
        self.assertEqual((other.status_code, other.data['code']), (400, 'doctor_change'))

    # 2. Branch access
    def test_branch_staff_cannot_act_on_another_branch(self):
        appt = self._appointment(start=time(23, 0))
        self.client.force_authenticate(user=self.utr_staff)
        base = f'/api/appointments/{appt.id}'
        self.assertEqual(self.client.post(f'{base}/check_in/').status_code, 404)
        self.assertEqual(self.client.post(f'{base}/cancel/', {}, format='json').status_code, 404)
        self.assertEqual(self.client.post(f'{base}/reschedule/', {
            'schedule': self.sched_mon.id, 'date': self.next_mon.isoformat(), 'start_time': '16:00',
        }, format='json').status_code, 404)
        self.assertEqual(self.client.get(f'/api/queues/{self.sched_today.id}/').status_code, 404)
        self.assertEqual(self.client.post('/api/appointments/', {
            'schedule': self.sched_mon.id, 'date': self.next_mon.isoformat(),
            'start_time': '16:00', 'patient': self.patient.id,
        }, format='json').data['code'], 'other_branch')
        self.assertEqual(self.client.post('/api/test-orders/', {
            'patient': self.patient.id, 'branch': self.dhanmondi.id, 'test_ids': [self.cbc.id],
        }, format='json').data['code'], 'other_branch')

        self.client.force_authenticate(user=self.dhn_staff)
        self.assertEqual(self.client.get(f'/api/queues/{self.sched_today.id}/').status_code, 200)
        self.assertEqual(self.client.post(f'{base}/check_in/').status_code, 200)

    def test_branch_lab_cannot_act_on_another_branch(self):
        order = TestOrder.objects.create(patient=self.patient, branch=self.dhanmondi, created_by=self.staff_central)
        item = TestOrderItem.objects.create(order=order, test=self.cbc, price=self.cbc.price)
        self.client.force_authenticate(user=self.utr_lab)
        base = f'/api/test-items/{item.id}'
        self.assertEqual(self.client.get(f'{base}/timeline/').status_code, 404)
        self.assertEqual(self.client.post(f'{base}/collect/', {}, format='json').status_code, 404)
        self.client.force_authenticate(user=self.utr_staff)
        self.assertEqual(self.client.post(f'{base}/cancel/', {}, format='json').status_code, 404)
        self.client.force_authenticate(user=self.lab_tech)
        self.assertEqual(self.client.get(f'{base}/timeline/').status_code, 200)
        self.assertEqual(self.client.post(f'{base}/collect/', {}, format='json').status_code, 200)

    # 3. Consultation history
    def test_consultation_edit_keeps_previous_version_and_untouched_fields(self):
        appt = self._appointment(status=Appointment.IN_CONSULTATION)
        url = f'/api/appointments/{appt.id}/consultation/'
        self.client.force_authenticate(user=self.doc_user)
        first = self.client.post(url, {'diagnosis': 'Flu', 'prescription': 'Drug A'}, format='json')
        self.assertEqual((first.status_code, first.data['version']), (201, 1))
        second = self.client.post(url, {'diagnosis': 'Dengue', 'version': 1}, format='json')
        self.assertEqual(second.status_code, 200)
        self.assertEqual((second.data['version'], second.data['prescription']), (2, 'Drug A'))
        stale = self.client.post(url, {'diagnosis': 'Typhoid', 'version': 1}, format='json')
        self.assertEqual((stale.status_code, stale.data['code']), (409, 'version_conflict'))

        revisions = self.client.get(f'{url}revisions/')
        self.assertEqual(revisions.status_code, 200)
        self.assertEqual([(r['version'], r['diagnosis']) for r in revisions.data], [(1, 'Flu')])
        log = AuditLog.objects.get(action='consultation.updated')
        self.assertEqual(log.changes, {'version': [1, 2], 'fields': ['diagnosis']})
        self.client.force_authenticate(user=self.other_doc_user)
        self.assertEqual(self.client.get(f'{url}revisions/').status_code, 404)
        self.client.force_authenticate(user=self.dhn_staff)
        self.assertEqual(self.client.get(f'{url}revisions/').status_code, 403)

    # 4. Login throttling
    def _bad_login(self, forwarded):
        return self.client.post(
            '/api/auth/jwt/create/', {'email': self.patient_user.email, 'password': 'Wrong!'},
            format='json', HTTP_X_FORWARDED_FOR=forwarded,
        ).status_code

    def test_spoofed_forwarded_header_cannot_bypass_login_limit_or_fake_audit_ip(self):
        codes = [self._bad_login(f'9.9.9.{i}') for i in range(12)]
        self.assertEqual(codes[-1], status.HTTP_429_TOO_MANY_REQUESTS)
        log = AuditLog.objects.filter(action='auth.login_failed').first()
        self.assertEqual(log.ip_address, '127.0.0.1')

    def test_trusted_proxy_address_is_used_when_configured(self):
        with override_settings(REST_FRAMEWORK={**BackendHardeningTests.settings_drf(), 'NUM_PROXIES': 1}):
            self._bad_login('6.6.6.6, 5.5.5.5')
            self._bad_login('not-an-ip')
        ips = list(AuditLog.objects.filter(action='auth.login_failed').order_by('id').values_list('ip_address', flat=True))
        self.assertEqual(ips, ['5.5.5.5', None])

    # 5. Accountability
    def test_master_data_changes_and_deletes_are_audited(self):
        self.client.force_authenticate(user=self.admin_user)
        self.client.patch(f'/api/doctors/{self.doctor.id}/', {'consultation_fee': '1500.00'}, format='json')
        self.client.patch(f'/api/tests/{self.cbc.id}/', {'price': '650.00'}, format='json')
        self.assertEqual(
            AuditLog.objects.get(action='doctor.updated').changes, {'consultation_fee': ['1000.00', '1500.00']},
        )
        self.assertEqual(AuditLog.objects.get(action='test.updated').changes, {'price': ['500.00', '650.00']})

        spare = self._patient(4)
        self.assertEqual(self.client.delete(f'/api/patients/{spare.id}/').status_code, 204)
        log = AuditLog.objects.get(action='patient.deleted')
        self.assertEqual((log.object_id, log.actor), (str(spare.id), self.admin_user))

        self._appointment()
        used = self.client.delete(f'/api/patients/{self.patient.id}/')
        self.assertEqual((used.status_code, used.data['code']), (409, 'in_use'))
        self.assertEqual(AuditLog.objects.filter(action='patient.deleted').count(), 1)

    def test_admin_panel_cannot_bypass_clinical_rules_and_audits_master_data(self):
        self.client.force_login(self.admin_user)
        request = RequestFactory().get('/admin/')
        request.user = self.admin_user
        for model in (
            Patient, Appointment, Consultation, DoctorSchedule, DoctorLeave,
            TestOrder, TestOrderItem, Report, Notification,
        ):
            model_admin = django_admin.site._registry[model]
            self.assertTrue(model_admin.has_view_permission(request), model)
            self.assertFalse(model_admin.has_add_permission(request), model)
            self.assertFalse(model_admin.has_change_permission(request), model)
            self.assertFalse(model_admin.has_delete_permission(request), model)

        form = {
            'user': self.doc_user.id, 'clinic': self.clinic.id, 'branch': self.dhanmondi.id,
            'specialty': 'Cardiology', 'qualification': 'MBBS, MD', 'consultation_fee': '1200.00',
            'bio': '', 'is_active': 'on',
        }
        url = f'/admin/clinic/doctor/{self.doctor.id}/change/'
        self.assertEqual(self.client.post(url, form).status_code, 302)
        self.assertEqual(
            AuditLog.objects.get(action='doctor.updated').changes, {'consultation_fee': ['1000.00', '1200.00']},
        )

        # A doctor with upcoming patients cannot silently disappear.
        self._appointment(self.sched_mon, self.next_mon, time(16, 0), 1)
        form.pop('is_active')
        self.assertEqual(self.client.post(url, form).status_code, 200)
        self.doctor.refresh_from_db()
        self.assertTrue(self.doctor.is_active)

    def test_admin_panel_flag_does_not_let_desk_staff_edit_fees_by_api(self):
        self.dhn_staff.is_staff = True
        self.dhn_staff.save()
        self.client.force_authenticate(user=self.dhn_staff)
        res = self.client.patch(f'/api/doctors/{self.doctor.id}/', {'consultation_fee': '1'}, format='json')
        self.assertEqual(res.status_code, 403)

    # 6. Desk privacy
    def test_desk_does_not_see_clinical_notes_or_bulk_results(self):
        appt = self._appointment(status=Appointment.COMPLETED)
        Consultation.objects.create(appointment=appt, diagnosis='Private', recorded_by=self.doc_user)
        order = TestOrder.objects.create(patient=self.patient, branch=self.dhanmondi, created_by=self.staff_central)
        item = TestOrderItem.objects.create(
            order=order, test=self.cbc, price=self.cbc.price, status=TestOrderItem.READY,
        )
        report = Report.objects.create(
            item=item, status=Report.READY, results=[{'name': 'Hemoglobin', 'value': '7', 'flag': 'LOW'}],
            remarks='Secret remark', prepared_by=self.lab_tech, reviewed_by=self.pathologist, approved_at=self.now,
        )
        self.client.force_authenticate(user=self.dhn_staff)
        history = self.client.get(f'/api/patients/{self.patient.id}/history/')
        self.assertEqual(history.status_code, 200)
        self.assertIsNone(history.data['appointments'][0]['consultation'])
        self.assertEqual(history.data['reports'][0]['id'], str(report.id))
        for url in (f'/api/patients/{self.patient.id}/history/', '/api/reports/', '/api/test-items/'):
            body = self.client.get(url).content.decode()
            self.assertNotIn('Secret remark', body, url)
            self.assertNotIn('"LOW"', body, url)

        # Opening one report to print it stays possible, and is logged.
        self.assertEqual(self.client.get(f'/api/reports/{report.id}/').data['remarks'], 'Secret remark')
        self.assertTrue(AuditLog.objects.filter(action='report.viewed', actor=self.dhn_staff).exists())

        self.client.force_authenticate(user=self.lab_tech)
        self.assertIn('Secret remark', self.client.get('/api/test-items/').content.decode())


class ReviewFindingsTests(HospitalFixture, APITestCase):
    def setUp(self):
        super().setUp()
        self.today_appt = Appointment.objects.create(
            patient=self.patient, doctor=self.doctor, clinic=self.clinic, branch=self.dhanmondi,
            schedule=self.sched_today, date=self.today, start_time=time(22, 0), serial=45,
        )
        self.lipid = Test.objects.create(
            code='LIP', name='Lipid Profile', category='Biochemistry', sample_type='Blood',
            price=Decimal('1500.00'), turnaround_hours=6,
            parameters=[{'name': 'Cholesterol', 'unit': 'mg/dL', 'low': 0, 'high': 200}],
        )

    def _as(self, user):
        self.client.force_authenticate(user=user)
        return self.client

    def _order(self, *tests):
        res = self._as(self.staff_central).post('/api/test-orders/', {
            'patient': self.patient.id, 'branch': self.dhanmondi.id, 'test_ids': [t.id for t in tests],
        }, format='json')
        self.assertEqual(res.status_code, 201)
        return res.data

    def _item_action(self, user, item_id, action, **data):
        res = self._as(user).post(f'/api/test-items/{item_id}/{action}/', data, format='json')
        self.assertEqual(res.status_code, 200, f'{action}: {res.data}')
        return res.data

    def _release(self, item_id, value):
        self._item_action(self.lab_tech, item_id, 'submit', values={'Hemoglobin': value})
        return self._item_action(self.pathologist, item_id, 'approve')

    def test_one_patient_is_not_registered_twice_with_another_phone_format(self):
        data = {'full_name': 'Rina Begum', 'date_of_birth': '1990-01-01', 'gender': 'F'}
        client = self._as(self.staff_central)
        first = client.post('/api/patients/', {**data, 'phone': '+8801911000000'}, format='json')
        self.assertEqual((first.status_code, first.data['phone']), (201, '01911000000'))
        for phone in ('01911000000', '8801911000000', '1911000000', '008801911000000'):
            again = client.post('/api/patients/', {**data, 'phone': phone}, format='json')
            self.assertEqual((again.status_code, again.data['code']), (409, 'duplicate_patient'), phone)
        found = client.get('/api/patients/', {'search': '+8801911000000'})
        self.assertEqual([p['id'] for p in found.data['results']], [first.data['id']])

    def test_patient_cannot_rewrite_own_identity_but_can_update_contact(self):
        url = f'/api/patients/{self.patient.id}/'
        for change in ({'full_name': 'Someone Else'}, {'date_of_birth': '2000-01-01'}, {'gender': 'F'}):
            res = self._as(self.patient_user).patch(url, change, format='json')
            self.assertEqual((res.status_code, res.data['code']), (400, 'identity_locked'))
        ok = self.client.patch(url, {'full_name': 'Arif Mia', 'address': 'Mirpur'}, format='json')
        self.assertEqual((ok.status_code, ok.data['address']), (200, 'Mirpur'))
        fixed = self._as(self.staff_central).patch(url, {'full_name': 'Arif Miah'}, format='json')
        self.assertEqual(fixed.status_code, 200)

    def test_delivered_report_can_be_corrected_and_patient_is_warned(self):
        item_id = self._order(self.cbc)['items'][0]['id']
        self._item_action(self.lab_tech, item_id, 'collect')
        self._item_action(self.lab_tech, item_id, 'start')
        self._release(item_id, '14')
        self._item_action(self.staff_central, item_id, 'deliver')

        amended = self._item_action(self.pathologist, item_id, 'amend', reason='Wrong unit')
        self.assertEqual((amended['status'], amended['delivered_at']), (TestOrderItem.IN_PROGRESS, None))
        self.assertTrue(Notification.objects.filter(patient=self.patient, title='Report Being Corrected').exists())
        reports = self._as(self.patient_user).get('/api/reports/').data['results']
        self.assertEqual([r['under_revision'] for r in reports], [True])

        self.assertEqual(self._release(item_id, '13')['status'], TestOrderItem.READY)
        reports = self._as(self.patient_user).get('/api/reports/').data['results']
        self.assertEqual([(r['version_no'], r['under_revision']) for r in reports], [(2, False)])

    def test_cancelling_tests_shrinks_the_discount_with_the_bill(self):
        order = self._order(self.cbc, self.lipid)
        invoice = Invoice.objects.get(test_order_id=order['id'])
        res = self.client.post(f'/api/invoices/{invoice.id}/discount/', {'amount': '200', 'reason': 'Senior'}, format='json')
        self.assertEqual(res.status_code, 200)
        lipid_item = next(i for i in order['items'] if i['test'] == self.lipid.id)
        self._item_action(self.staff_central, lipid_item['id'], 'cancel')
        invoice.refresh_from_db()
        self.assertEqual((invoice.subtotal, invoice.discount, invoice.total), (500, 50, 450))

    def test_forgotten_consultation_is_closed_and_billed_once(self):
        past = Appointment.objects.create(
            patient=self.patient, doctor=self.doctor, clinic=self.clinic, branch=self.dhanmondi,
            schedule=self.sched_today, date=self.today - timedelta(days=7), start_time=time(10, 0), serial=21,
            status=Appointment.IN_CONSULTATION, called_at=self.now - timedelta(days=7),
        )
        call_command('run_jobs')
        call_command('run_jobs')
        past.refresh_from_db()
        self.assertEqual(past.status, Appointment.COMPLETED)
        self.assertEqual(past.completed_at, past.called_at + timedelta(minutes=30))
        self.assertEqual(Invoice.objects.filter(appointment=past).count(), 1)
        self.assertEqual(AuditLog.objects.filter(action='appointment.completed', object_id=str(past.pk)).count(), 1)

    def test_overdue_sample_reaches_the_right_employee_once_a_day(self):
        far_lab = User.objects.create_user(
            email='far.lab@sebasetu.com', password='Password123!', role=User.LAB_TECH, branch=self.uttara,
        )
        item_id = self._order(self.cbc)['items'][0]['id']
        self._item_action(self.lab_tech, item_id, 'collect')
        TestOrderItem.objects.filter(pk=item_id).update(due_at=self.now - timedelta(hours=1))
        call_command('run_jobs')
        call_command('run_jobs')
        mine = self._as(self.lab_tech).get('/api/notifications/').data['results']
        self.assertEqual([n['title'] for n in mine], ['Sample Overdue'])
        self.assertEqual(self.client.post('/api/notifications/read_all/').status_code, 200)
        self.assertEqual(self.client.get('/api/notifications/unread_count/').data['unread'], 0)
        for other in (far_lab, self.pathologist, self.staff_central):
            self.assertEqual(self._as(other).get('/api/notifications/').data['results'], [])
        # An admin clearing their own list must not mark patients' notifications as read.
        self._as(self.superuser).post('/api/notifications/read_all/')
        self.assertTrue(Notification.objects.filter(patient=self.patient, read_at__isnull=True).exists())

    def test_doctor_orders_tests_only_for_own_patients(self):
        body = {'patient': self.patient.id, 'branch': self.dhanmondi.id, 'test_ids': [self.cbc.id]}
        denied = self._as(self.other_doc_user).post('/api/test-orders/', body, format='json')
        self.assertEqual((denied.status_code, denied.data['code']), (400, 'not_your_patient'))
        self.assertEqual(self._as(self.doc_user).post('/api/test-orders/', body, format='json').status_code, 201)

    def test_patient_cannot_hoard_slots_but_desk_can_still_book(self):
        def book(user, week, **extra):
            return self._as(user).post('/api/appointments/', {
                'schedule': (self.sched_mon if week % 2 else self.sched_wed).id,
                'date': ((self.next_mon if week % 2 else self.next_wed) + timedelta(days=7 * (week // 2))).isoformat(),
                'start_time': '16:00', **extra,
            }, format='json')

        codes = [book(self.patient_user, week) for week in range(5)]
        self.assertEqual([r.status_code for r in codes], [201, 201, 201, 201, 400])  # plus today's booking
        self.assertEqual(codes[-1].data['code'], 'booking_limit')
        self.assertEqual(book(self.staff_central, 4, patient=self.patient.id).status_code, 201)

    # Accounts
    def _login(self, email, password):
        return self.client.post('/api/auth/jwt/create/', {'email': email, 'password': password}, format='json')

    def test_email_is_one_account_whatever_the_letter_case(self):
        body = {'email': 'New.User@Example.com', 'password': 'Zx9!kkpqW'}
        created = self.client.post('/api/auth/users/', body, format='json')
        self.assertEqual((created.status_code, created.data['email']), (201, 'new.user@example.com'))
        again = self.client.post('/api/auth/users/', {**body, 'email': 'new.user@example.com'}, format='json')
        self.assertEqual(again.status_code, 400)
        again = self.client.post('/api/auth/users/', {**body, 'email': 'NEW.user@example.com'}, format='json')
        self.assertEqual(again.status_code, 400)
        self.assertEqual(self._login('NEW.USER@example.com', 'Zx9!kkpqW').status_code, 200)

    def test_password_change_ends_every_old_session(self):
        tokens = self._login(self.patient_user.email, 'Password123!').data
        self.client.credentials(HTTP_AUTHORIZATION=f"JWT {tokens['access']}")
        changed = self.client.post('/api/auth/users/set_password/', {
            'current_password': 'Password123!', 'new_password': 'Zx9!kkpqW2',
        }, format='json')
        self.assertEqual(changed.status_code, 204)
        self.assertEqual(self.client.get('/api/auth/users/me/').status_code, 401)
        self.client.credentials()
        self.assertEqual(
            self.client.post('/api/auth/jwt/refresh/', {'refresh': tokens['refresh']}, format='json').status_code, 401,
        )
        self.assertTrue(AuditLog.objects.filter(action='auth.password_changed', actor=self.patient_user).exists())
        self.assertEqual(self._login(self.patient_user.email, 'Zx9!kkpqW2').status_code, 200)

    def test_admin_resets_a_forgotten_password_and_old_sessions_end(self):
        old = self._login(self.patient_user.email, 'Password123!').data
        self.client.force_login(self.superuser)
        self.client.post(f'/admin/users/user/{self.patient_user.pk}/password/', {
            'password1': 'Zx9!kkpqW3', 'password2': 'Zx9!kkpqW3', 'usable_password': 'true',
        })
        self.client.logout()
        self.assertEqual(self._login(self.patient_user.email, 'Zx9!kkpqW3').status_code, 200)
        refreshed = self.client.post('/api/auth/jwt/refresh/', {'refresh': old['refresh']}, format='json')
        for access in filter(None, (old['access'], refreshed.data.get('access'))):
            self.client.credentials(HTTP_AUTHORIZATION=f'JWT {access}')
            self.assertEqual(self.client.get('/api/auth/users/me/').status_code, 401)


class DoctorAbsenceAndScheduleChangeTests(HospitalFixture, APITestCase):
    def setUp(self):
        super().setUp()
        self.dhn_staff = User.objects.create_user(
            email='dhn.desk@sebasetu.com', password='Password123!', role=User.STAFF, branch=self.dhanmondi,
        )
        self.utr_staff = User.objects.create_user(
            email='utr.desk@sebasetu.com', password='Password123!', role=User.STAFF, branch=self.uttara,
        )

    def _as(self, user):
        self.client.force_authenticate(user=user)
        return self.client

    def _appointment(self, start=time(23, 0), schedule=None, day=None, **extra):
        return Appointment.objects.create(**{
            'patient': self.patient, 'doctor': self.doctor, 'clinic': self.clinic, 'branch': self.dhanmondi,
            'schedule': schedule or self.sched_today, 'date': day or self.today,
            'start_time': start, 'serial': 1, **extra,
        })

    def _upcoming(self):
        return self._appointment(time(16, 0), self.sched_mon, self.next_mon)

    def _titles(self, user):
        return [n['title'] for n in self._as(user).get('/api/notifications/').data['results']]

    def test_emergency_leave_finishes_and_bills_a_visit_that_already_has_notes(self):
        seen = self._appointment(time(0, 0), status=Appointment.IN_CONSULTATION, called_at=self.now)
        Consultation.objects.create(appointment=seen, diagnosis='Flu', recorded_by=self.doc_user)
        res = self._as(self.doc_user).post('/api/leaves/emergency/', {'reason': 'Family'}, format='json')
        self.assertEqual((res.status_code, res.data['affected_appointments']), (201, 0))
        seen.refresh_from_db()
        self.assertEqual(seen.status, Appointment.COMPLETED)
        self.assertEqual(Invoice.objects.filter(appointment=seen).count(), 1)
        self.assertEqual(Notification.objects.filter(patient=self.patient).count(), 0)

    def test_leave_covers_every_slot_it_overlaps(self):
        half = self._upcoming()  # 16:00-16:30
        before = self._appointment(time(17, 30), self.sched_mon, self.next_mon + timedelta(days=7))
        res = self._as(self.doc_user).post('/api/leaves/', {
            'start_date': self.next_mon.isoformat(), 'end_date': (self.next_mon + timedelta(days=7)).isoformat(),
            'start_time': '16:15', 'end_time': '17:30', 'reason': 'Meeting',
        }, format='json')
        self.assertEqual(res.data['affected_appointments'], 1)
        half.refresh_from_db()
        before.refresh_from_db()
        self.assertEqual((half.status, before.status), (Appointment.NEEDS_RESCHEDULE, Appointment.BOOKED))
        slots = self.client.get(f'/api/doctors/{self.doctor.id}/slots/', {'date': self.next_mon.isoformat()})
        away = [str(x['start_time'])[:5] for x in slots.data[0]['slots'] if x['status'] == 'doctor_away']
        self.assertEqual(away, ['16:00', '16:30', '17:00'])

    def test_cancelled_leave_tells_displaced_patients_once_and_old_slot_can_be_taken_back(self):
        appt = self._upcoming()
        leave = self._as(self.doc_user).post('/api/leaves/', {
            'start_date': self.next_mon.isoformat(), 'end_date': self.next_mon.isoformat(), 'reason': 'Trip',
        }, format='json').data
        for _ in range(2):
            self.assertEqual(self._as(self.doc_user).post(f"/api/leaves/{leave['id']}/cancel/").status_code, 200)
        self.assertEqual(self._titles(self.patient_user).count('Doctor Available Again'), 1)
        self.assertEqual(AuditLog.objects.filter(action='leave.cancelled').count(), 1)
        back = self.client.post(f'/api/appointments/{appt.id}/reschedule/', {
            'schedule': self.sched_mon.id, 'date': self.next_mon.isoformat(), 'start_time': '16:00',
        }, format='json')
        self.assertEqual((back.status_code, back.data['status']), (200, Appointment.BOOKED))

    def test_no_available_again_message_while_another_leave_still_covers_the_day(self):
        self._upcoming()
        body = {'start_date': self.next_mon.isoformat(), 'end_date': self.next_mon.isoformat()}
        first = self._as(self.doc_user).post('/api/leaves/', {**body, 'reason': 'Trip'}, format='json').data
        self.client.post('/api/leaves/', {**body, 'reason': 'Exam'}, format='json')
        self.client.post(f"/api/leaves/{first['id']}/cancel/")
        self.assertNotIn('Doctor Available Again', self._titles(self.patient_user))

    def test_missed_patient_cannot_check_in_after_doctor_left(self):
        missed = self._appointment(time(0, 0), status=Appointment.NO_SHOW)
        self._as(self.doc_user).post('/api/leaves/emergency/', {'reason': 'Family'}, format='json')
        res = self._as(self.dhn_staff).post(f'/api/appointments/{missed.id}/check_in/')
        self.assertEqual((res.status_code, res.data['code']), (409, 'doctor_unavailable'))

    def test_desk_and_doctor_hear_about_leave_and_schedule_changes(self):
        self._upcoming()
        self._as(self.superuser).post('/api/leaves/', {
            'doctor': self.doctor.id, 'start_date': self.next_wed.isoformat(),
            'end_date': self.next_wed.isoformat(), 'reason': 'Training',
        }, format='json')
        DoctorSchedule.objects.filter(pk=self.sched_today.pk).update(is_active=False)
        self._as(self.superuser).patch(
            f'/api/schedules/{self.sched_mon.id}/', {'start_time': '17:00'}, format='json',
        )
        for user in (self.dhn_staff, self.doc_user):
            self.assertEqual(self._titles(user), ['Doctor Schedule Changed', 'Doctor Unavailable'])
        self.assertEqual(self._titles(self.utr_staff), [])

    def test_nothing_can_silently_strand_booked_patients(self):
        self._upcoming()
        admin = self._as(self.superuser)
        moved = admin.patch(f'/api/doctors/{self.doctor.id}/', {'branch': self.uttara.id}, format='json')
        self.assertEqual(moved.status_code, 400)
        for obj, field, value in (
            (self.doctor, 'is_active', False), (self.doctor, 'branch', self.uttara),
            (self.dhanmondi, 'is_active', False), (self.clinic, 'is_active', False),
            (self.doc_user, 'is_active', False), (self.doc_user, 'role', User.STAFF),
        ):
            fresh = type(obj).objects.get(pk=obj.pk)
            setattr(fresh, field, value)
            with self.assertRaises(ValidationError, msg=f'{obj} {field}'):
                fresh.clean()

        self.client.force_login(self.superuser)
        page = self.client.post(f'/admin/users/user/{self.doc_user.pk}/change/', {
            'email': self.doc_user.email, 'role': User.DOCTOR, 'date_joined_0': '2026-01-01', 'date_joined_1': '00:00:00',
        })
        self.assertEqual(page.status_code, 200)
        self.doc_user.refresh_from_db()
        self.assertTrue(self.doc_user.is_active)

        Appointment.objects.update(status=Appointment.CANCELLED)
        for obj in (self.doctor, self.dhanmondi, self.clinic, self.doc_user):
            fresh = type(obj).objects.get(pk=obj.pk)
            fresh.is_active = False
            fresh.clean()

    def test_closed_branch_takes_no_bookings(self):
        Branch.objects.filter(pk=self.dhanmondi.pk).update(is_active=False)
        res = self._as(self.patient_user).post('/api/appointments/', {
            'schedule': self.sched_mon.id, 'date': self.next_mon.isoformat(), 'start_time': '16:00',
        }, format='json')
        self.assertEqual((res.status_code, res.data['code']), (409, 'session_closed'))

    def test_people_can_find_their_own_queue(self):
        me = self._as(self.doc_user).get('/api/auth/users/me/').data
        self.assertEqual(me['doctor_id'], self.doctor.id)
        self.assertEqual(self._as(self.patient_user).get('/api/auth/users/me/').data['doctor_id'], None)
        desk = self._as(self.dhn_staff).get('/api/auth/users/me/').data
        self.assertEqual(desk['branch_name'], self.dhanmondi.name)
        queue = next(q for q in self.client.get('/api/queues/').data if q['doctor_id'] == self.doctor.id)
        self.assertEqual((queue['branch_id'], queue['branch_name']), (self.dhanmondi.id, self.dhanmondi.name))

    def test_browser_may_send_the_payment_header(self):
        res = self.client.options(
            '/api/invoices/1/pay/',
            HTTP_ORIGIN='http://localhost:5173',
            HTTP_ACCESS_CONTROL_REQUEST_METHOD='POST',
            HTTP_ACCESS_CONTROL_REQUEST_HEADERS='authorization,content-type,idempotency-key',
        )
        self.assertIn('idempotency-key', res['Access-Control-Allow-Headers'])
