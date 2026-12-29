from datetime import date, time, timedelta

from django.contrib.auth import get_user_model
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from appointment.models import Appointment
from clinic.models import Clinic, Doctor, DoctorSchedule
from notification.models import Notification
from patient.models import Patient

User = get_user_model()


def next_weekday(weekday):
    today = timezone.localdate()
    days_ahead = (weekday - today.weekday()) % 7
    if days_ahead == 0:
        days_ahead = 7
    return today + timedelta(days=days_ahead)


class DoctorUnavailabilityAndNotificationTests(APITestCase):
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
            role=User.STAFF,
        )
        self.doc_a_user = User.objects.create_user(
            email='dr.a@sebasetu.com',
            password='Password123!',
            first_name='Anisur',
            last_name='Rahman',
            role=User.DOCTOR,
        )
        self.doc_b_user = User.objects.create_user(
            email='dr.b@sebasetu.com',
            password='Password123!',
            first_name='Farhana',
            last_name='Kabir',
            role=User.DOCTOR,
        )
        self.clinic = Clinic.objects.create(
            name='SebaSetu Banani',
            code='BNN',
            address='Road 11, Banani',
            phone='01700000010',
        )
        self.doc_a = Doctor.objects.create(
            user=self.doc_a_user,
            clinic=self.clinic,
            specialty='Medicine',
            qualification='MBBS, FCPS',
            consultation_fee='800.00',
        )
        self.doc_b = Doctor.objects.create(
            user=self.doc_b_user,
            clinic=self.clinic,
            specialty='Pediatrics',
            qualification='MBBS, DCH',
            consultation_fee='750.00',
        )
        self.target_monday = next_weekday(0)
        self.sched_a = DoctorSchedule.objects.create(
            doctor=self.doc_a,
            weekday=0,
            start_time=time(16, 0),
            end_time=time(22, 0),
            slot_minutes=30,
            room='201',
        )
        self.sched_b = DoctorSchedule.objects.create(
            doctor=self.doc_b,
            weekday=0,
            start_time=time(16, 0),
            end_time=time(22, 0),
            slot_minutes=30,
            room='202',
        )

        self.patient_users = []
        self.appointments_a = []
        for idx in range(3):
            u = User.objects.create_user(
                email=f'pat_a_{idx}@sebasetu.com',
                password='Password123!',
                role=User.PATIENT,
            )
            p = Patient.objects.create(
                user=u,
                full_name=f'Patient A{idx + 1}',
                phone=f'0173000000{idx}',
                date_of_birth=date(1994, 4, idx + 1),
                gender='M',
            )
            appt = Appointment.objects.create(
                patient=p,
                doctor=self.doc_a,
                clinic=self.clinic,
                schedule=self.sched_a,
                date=self.target_monday,
                start_time=time(16 + (idx // 2), 30 * (idx % 2)),
                serial=idx + 1,
                booked_by=u,
            )
            self.patient_users.append((u, p))
            self.appointments_a.append(appt)

        # Unrelated patient booked with Doctor B
        self.other_user = User.objects.create_user(
            email='pat_b@sebasetu.com',
            password='Password123!',
            role=User.PATIENT,
        )
        self.other_patient = Patient.objects.create(
            user=self.other_user,
            full_name='Patient B1',
            phone='01740000001',
            date_of_birth=date(1995, 5, 5),
            gender='F',
        )
        self.appt_b = Appointment.objects.create(
            patient=self.other_patient,
            doctor=self.doc_b,
            clinic=self.clinic,
            schedule=self.sched_b,
            date=self.target_monday,
            start_time=time(16, 0),
            serial=1,
            booked_by=self.other_user,
        )

    def assertNoDuplicateQueries(self, queries):
        sql_list = [q['sql'] for q in queries]
        duplicates = [sql for sql in set(sql_list) if sql_list.count(sql) > 1]
        self.assertEqual(duplicates, [], f'Duplicate SQL queries detected: {duplicates}')

    def test_admin_can_list_only_their_own_notifications(self):
        Notification.objects.create(user=self.staff, title='For staff', body='x')
        Notification.objects.create(user=self.admin, title='For admin', body='x')
        self.client.force_authenticate(user=self.admin)
        self.assertEqual(self.client.get('/api/notifications/').data['count'], 2)
        mine = self.client.get('/api/notifications/?mine=true').data
        self.assertEqual([n['title'] for n in mine['results']], ['For admin'])

    def test_doctor_marking_unavailable_notifies_all_affected_patients_and_blocks_slots(self):
        self.client.force_authenticate(user=self.doc_a_user)
        with CaptureQueriesContext(connection) as ctx:
            res = self.client.post('/api/leaves/', {
                'start_date': self.target_monday.isoformat(),
                'end_date': self.target_monday.isoformat(),
                'reason': 'Emergency conference',
            })
            self.assertEqual(res.status_code, status.HTTP_201_CREATED)
        self.assertEqual(res.data['affected_appointments'], 3)
        self.assertNoDuplicateQueries(ctx)
        leave_id = res.data['id']

        # All 3 appointments of Doctor A moved to NEEDS_RESCHEDULE
        for appt in self.appointments_a:
            appt.refresh_from_db()
            self.assertEqual(appt.status, Appointment.NEEDS_RESCHEDULE)

        # Doctor B's appointment stays untouched
        self.appt_b.refresh_from_db()
        self.assertEqual(self.appt_b.status, Appointment.BOOKED)

        # Each affected patient receives "We are sorry" unavailable notification
        for user, _ in self.patient_users:
            self.client.force_authenticate(user=user)
            with CaptureQueriesContext(connection) as ctx:
                notif_res = self.client.get('/api/notifications/')
                self.assertEqual(notif_res.status_code, status.HTTP_200_OK)
            self.assertLessEqual(len(ctx), 2)
            self.assertNoDuplicateQueries(ctx)
            self.assertEqual(len(notif_res.data['results']), 1)
            msg = notif_res.data['results'][0]
            self.assertIn('Unavailable', msg['title'])
            self.assertIn('sorry', msg['body'].lower())
            self.assertIn('Dr. Anisur Rahman', msg['body'])
            self.assertEqual(msg['kind'], Notification.URGENT)

        # Unrelated patient of Doctor B gets NO notification
        self.client.force_authenticate(user=self.other_user)
        other_notifs = self.client.get('/api/notifications/')
        self.assertEqual(len(other_notifs.data['results']), 0)

        # Slots for Doctor A show doctor_away and booking returns 409 doctor_unavailable
        slots_res = self.client.get(
            f'/api/doctors/{self.doc_a.id}/slots/?date={self.target_monday.isoformat()}'
        )
        self.assertEqual(slots_res.data[0]['slots'][0]['status'], 'doctor_away')

        book_res = self.client.post('/api/appointments/', {
            'schedule': self.sched_a.id,
            'date': self.target_monday.isoformat(),
            'start_time': '16:00:00',
        })
        self.assertEqual(book_res.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(book_res.data['code'], 'doctor_unavailable')

        # Doctor cancels leave -> slots reopen as available
        self.client.force_authenticate(user=self.doc_a_user)
        cancel_res = self.client.post(f'/api/leaves/{leave_id}/cancel/')
        self.assertEqual(cancel_res.status_code, status.HTTP_200_OK)
        self.assertFalse(cancel_res.data['is_active'])

        slots_reopened = self.client.get(
            f'/api/doctors/{self.doc_a.id}/slots/?date={self.target_monday.isoformat()}'
        )
        self.assertEqual(slots_reopened.data[0]['slots'][0]['status'], 'available')

    def test_patient_can_check_unread_count_and_mark_notifications_read(self):
        self.client.force_authenticate(user=self.doc_a_user)
        self.client.post('/api/leaves/', {
            'start_date': self.target_monday.isoformat(),
            'end_date': self.target_monday.isoformat(),
            'reason': 'Sick leave',
        })

        user, _ = self.patient_users[0]
        self.client.force_authenticate(user=user)
        unread = self.client.get('/api/notifications/unread_count/')
        self.assertEqual(unread.status_code, status.HTTP_200_OK)
        self.assertEqual(unread.data['unread'], 1)

        notif_id = self.client.get('/api/notifications/').data['results'][0]['id']
        read_res = self.client.post(f'/api/notifications/{notif_id}/read/')
        self.assertEqual(read_res.status_code, status.HTTP_200_OK)
        self.assertIsNotNone(read_res.data['read_at'])

        unread_after = self.client.get('/api/notifications/unread_count/')
        self.assertEqual(unread_after.data['unread'], 0)

    def test_leave_rbac_blocks_patients_staff_and_other_doctors(self):
        for user in (self.patient_users[0][0], self.staff):
            self.client.force_authenticate(user=user)
            res = self.client.post('/api/leaves/', {
                'start_date': self.target_monday.isoformat(),
                'end_date': self.target_monday.isoformat(),
                'reason': 'Unauthorized',
            })
            self.assertEqual(res.status_code, status.HTTP_403_FORBIDDEN)

        # Doctor A creates a leave; Doctor B cannot cancel Doctor A's leave
        self.client.force_authenticate(user=self.doc_a_user)
        created = self.client.post('/api/leaves/', {
            'start_date': self.target_monday.isoformat(),
            'end_date': self.target_monday.isoformat(),
            'reason': 'Travel',
        })
        leave_id = created.data['id']

        self.client.force_authenticate(user=self.doc_b_user)
        res_other = self.client.post(f'/api/leaves/{leave_id}/cancel/')
        self.assertEqual(res_other.status_code, status.HTTP_404_NOT_FOUND)

    def test_tomorrow_leave_notifies_all_booked_patients_for_tomorrow(self):
        tomorrow = timezone.localdate() + timedelta(days=1)
        sched_tomorrow = DoctorSchedule.objects.create(
            doctor=self.doc_a,
            weekday=tomorrow.weekday(),
            start_time=time(16, 0),
            end_time=time(22, 0),
            slot_minutes=30,
            room='205',
        )
        tomorrow_appts = []
        for idx, (user, patient) in enumerate(self.patient_users):
            appt = Appointment.objects.create(
                patient=patient,
                doctor=self.doc_a,
                clinic=self.clinic,
                schedule=sched_tomorrow,
                date=tomorrow,
                start_time=time(16 + (idx // 2), 30 * (idx % 2)),
                serial=idx + 1,
                booked_by=user,
            )
            tomorrow_appts.append(appt)

        self.client.force_authenticate(user=self.doc_a_user)
        with CaptureQueriesContext(connection) as ctx:
            res = self.client.post('/api/leaves/', {
                'start_date': tomorrow.isoformat(),
                'end_date': tomorrow.isoformat(),
                'reason': 'Will not be in Dhaka tomorrow',
            })
            self.assertEqual(res.status_code, status.HTTP_201_CREATED)
        self.assertEqual(res.data['affected_appointments'], 3)
        self.assertFalse(res.data['is_emergency'])
        self.assertNoDuplicateQueries(ctx)

        for appt in tomorrow_appts:
            appt.refresh_from_db()
            self.assertEqual(appt.status, Appointment.NEEDS_RESCHEDULE)

        for user, _ in self.patient_users:
            self.client.force_authenticate(user=user)
            notifs = self.client.get('/api/notifications/').data['results']
            self.assertEqual(len(notifs), 1)
            self.assertIn('Will not be in Dhaka tomorrow', notifs[0]['body'])

    def test_mid_session_emergency_leave_notifies_waiting_and_upcoming_skips_completed(self):
        today = timezone.localdate()
        sched_today = DoctorSchedule.objects.create(
            doctor=self.doc_a,
            weekday=today.weekday(),
            start_time=time(0, 0),
            end_time=time(23, 30),
            slot_minutes=30,
            room='301',
        )

        # Patient 0 already completed consultation earlier today
        u_done = User.objects.create_user(
            email='done_today@sebasetu.com',
            password='Password123!',
            role=User.PATIENT,
        )
        p_done = Patient.objects.create(
            user=u_done,
            full_name='Completed Patient',
            phone='01780000001',
            date_of_birth=date(1990, 1, 1),
            gender='M',
        )
        appt_completed = Appointment.objects.create(
            patient=p_done,
            doctor=self.doc_a,
            clinic=self.clinic,
            schedule=sched_today,
            date=today,
            start_time=time(0, 0),
            serial=1,
            status=Appointment.COMPLETED,
            booked_by=u_done,
        )

        # Patient 1 checked in earlier and still waiting in lobby
        appt_waiting = Appointment.objects.create(
            patient=self.patient_users[0][1],
            doctor=self.doc_a,
            clinic=self.clinic,
            schedule=sched_today,
            date=today,
            start_time=time(0, 30),
            serial=2,
            status=Appointment.CHECKED_IN,
            booked_by=self.patient_users[0][0],
        )

        # Patient 2 currently in consultation when emergency occurs
        appt_in_consult = Appointment.objects.create(
            patient=self.patient_users[1][1],
            doctor=self.doc_a,
            clinic=self.clinic,
            schedule=sched_today,
            date=today,
            start_time=time(1, 0),
            serial=3,
            status=Appointment.IN_CONSULTATION,
            booked_by=self.patient_users[1][0],
        )

        # Patient 3 has upcoming slot later today
        appt_upcoming = Appointment.objects.create(
            patient=self.patient_users[2][1],
            doctor=self.doc_a,
            clinic=self.clinic,
            schedule=sched_today,
            date=today,
            start_time=time(23, 0),
            serial=47,
            status=Appointment.BOOKED,
            booked_by=self.patient_users[2][0],
        )

        # Doctor declares immediate emergency leave from login panel
        self.client.force_authenticate(user=self.doc_a_user)
        with CaptureQueriesContext(connection) as ctx:
            res = self.client.post('/api/leaves/emergency/', {
                'reason': 'Sudden surgical emergency',
            })
            self.assertEqual(res.status_code, status.HTTP_201_CREATED)
        self.assertTrue(res.data['is_emergency'])
        self.assertEqual(res.data['affected_appointments'], 3)
        self.assertNoDuplicateQueries(ctx)

        # Completed patient is untouched and gets NO notification
        appt_completed.refresh_from_db()
        self.assertEqual(appt_completed.status, Appointment.COMPLETED)
        self.client.force_authenticate(user=u_done)
        self.assertEqual(len(self.client.get('/api/notifications/').data['results']), 0)

        # Waiting, in-consultation, and upcoming patients all displaced and notified
        for appt, (user, _) in zip(
            (appt_waiting, appt_in_consult, appt_upcoming),
            self.patient_users,
        ):
            appt.refresh_from_db()
            self.assertEqual(appt.status, Appointment.NEEDS_RESCHEDULE)
            self.client.force_authenticate(user=user)
            notifs = self.client.get('/api/notifications/').data['results']
            self.assertEqual(len(notifs), 1)
            self.assertIn('Emergency', notifs[0]['title'])
            self.assertIn('sorry', notifs[0]['body'].lower())
            self.assertIn('Sudden surgical emergency', notifs[0]['body'])
            self.assertEqual(notifs[0]['kind'], Notification.URGENT)

        # Remaining slot later today is blocked as doctor_away
        slots_res = self.client.get(
            f'/api/doctors/{self.doc_a.id}/slots/?date={today.isoformat()}'
        )
        slot_23 = next(s for s in slots_res.data[0]['slots'] if s['start_time'] == '23:00:00')
        self.assertEqual(slot_23['status'], 'doctor_away')

        # Attempting to book 23:00 today returns 409 doctor_unavailable
        self.client.force_authenticate(user=self.other_user)
        book_res = self.client.post('/api/appointments/', {
            'schedule': sched_today.id,
            'date': today.isoformat(),
            'start_time': '23:00:00',
        })
        self.assertEqual(book_res.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(book_res.data['code'], 'doctor_unavailable')

    def test_emergency_leave_rbac_blocks_patients_and_staff(self):
        for user in (self.patient_users[0][0], self.staff):
            self.client.force_authenticate(user=user)
            res = self.client.post('/api/leaves/emergency/', {
                'reason': 'Not allowed',
            })
            self.assertEqual(res.status_code, status.HTTP_403_FORBIDDEN)
