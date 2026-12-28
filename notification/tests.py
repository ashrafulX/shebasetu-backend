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

    def test_doctor_marking_unavailable_notifies_all_affected_patients_and_blocks_slots(self):
        self.client.force_authenticate(user=self.doc_a_user)
        with CaptureQueriesContext(connection) as ctx:
            res = self.client.post('/api/v1/leaves/', {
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
                notif_res = self.client.get('/api/v1/notifications/')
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
        other_notifs = self.client.get('/api/v1/notifications/')
        self.assertEqual(len(other_notifs.data['results']), 0)

        # Slots for Doctor A show doctor_away and booking returns 409 doctor_unavailable
        slots_res = self.client.get(
            f'/api/v1/doctors/{self.doc_a.id}/slots/?date={self.target_monday.isoformat()}'
        )
        self.assertEqual(slots_res.data[0]['slots'][0]['status'], 'doctor_away')

        book_res = self.client.post('/api/v1/appointments/', {
            'schedule': self.sched_a.id,
            'date': self.target_monday.isoformat(),
            'start_time': '16:00:00',
        })
        self.assertEqual(book_res.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(book_res.data['code'], 'doctor_unavailable')

        # Doctor cancels leave -> slots reopen as available
        self.client.force_authenticate(user=self.doc_a_user)
        cancel_res = self.client.post(f'/api/v1/leaves/{leave_id}/cancel/')
        self.assertEqual(cancel_res.status_code, status.HTTP_200_OK)
        self.assertFalse(cancel_res.data['is_active'])

        slots_reopened = self.client.get(
            f'/api/v1/doctors/{self.doc_a.id}/slots/?date={self.target_monday.isoformat()}'
        )
        self.assertEqual(slots_reopened.data[0]['slots'][0]['status'], 'available')

    def test_patient_can_check_unread_count_and_mark_notifications_read(self):
        self.client.force_authenticate(user=self.doc_a_user)
        self.client.post('/api/v1/leaves/', {
            'start_date': self.target_monday.isoformat(),
            'end_date': self.target_monday.isoformat(),
            'reason': 'Sick leave',
        })

        user, _ = self.patient_users[0]
        self.client.force_authenticate(user=user)
        unread = self.client.get('/api/v1/notifications/unread_count/')
        self.assertEqual(unread.status_code, status.HTTP_200_OK)
        self.assertEqual(unread.data['unread'], 1)

        notif_id = self.client.get('/api/v1/notifications/').data['results'][0]['id']
        read_res = self.client.post(f'/api/v1/notifications/{notif_id}/read/')
        self.assertEqual(read_res.status_code, status.HTTP_200_OK)
        self.assertIsNotNone(read_res.data['read_at'])

        unread_after = self.client.get('/api/v1/notifications/unread_count/')
        self.assertEqual(unread_after.data['unread'], 0)

    def test_leave_rbac_blocks_patients_staff_and_other_doctors(self):
        for user in (self.patient_users[0][0], self.staff):
            self.client.force_authenticate(user=user)
            res = self.client.post('/api/v1/leaves/', {
                'start_date': self.target_monday.isoformat(),
                'end_date': self.target_monday.isoformat(),
                'reason': 'Unauthorized',
            })
            self.assertEqual(res.status_code, status.HTTP_403_FORBIDDEN)

        # Doctor A creates a leave; Doctor B cannot cancel Doctor A's leave
        self.client.force_authenticate(user=self.doc_a_user)
        created = self.client.post('/api/v1/leaves/', {
            'start_date': self.target_monday.isoformat(),
            'end_date': self.target_monday.isoformat(),
            'reason': 'Travel',
        })
        leave_id = created.data['id']

        self.client.force_authenticate(user=self.doc_b_user)
        res_other = self.client.post(f'/api/v1/leaves/{leave_id}/cancel/')
        self.assertEqual(res_other.status_code, status.HTTP_404_NOT_FOUND)
