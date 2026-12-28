from datetime import date, time, timedelta

from django.contrib.auth import get_user_model
from django.db import IntegrityError, connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from appointment.models import Appointment
from clinic.models import Clinic, Doctor, DoctorSchedule
from patient.models import Patient

User = get_user_model()


def next_weekday(weekday):
    today = timezone.localdate()
    days_ahead = (weekday - today.weekday()) % 7
    if days_ahead == 0:
        days_ahead = 7
    return today + timedelta(days=days_ahead)


class AppointmentAPITests(APITestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(
            email='admin@sebasetu.com',
            password='Password123!',
            first_name='Admin',
            last_name='User',
        )
        self.doc_user = User.objects.create_user(
            email='dr.karim@sebasetu.com',
            password='Password123!',
            first_name='Fazlul',
            last_name='Karim',
        )
        self.doc2_user = User.objects.create_user(
            email='dr.nadia@sebasetu.com',
            password='Password123!',
            first_name='Nadia',
            last_name='Islam',
        )
        self.user1 = User.objects.create_user(
            email='patient1@sebasetu.com',
            password='Password123!',
            first_name='Rahim',
            last_name='Uddin',
        )
        self.user2 = User.objects.create_user(
            email='patient2@sebasetu.com',
            password='Password123!',
            first_name='Salma',
            last_name='Begum',
        )
        self.user_no_profile = User.objects.create_user(
            email='noprofile@sebasetu.com',
            password='Password123!',
            first_name='No',
            last_name='Profile',
        )

        self.clinic = Clinic.objects.create(
            name='SebaSetu Dhanmondi',
            code='DHN',
            address='Road 27, Dhanmondi',
            phone='01711000001',
        )
        self.doctor = Doctor.objects.create(
            user=self.doc_user,
            clinic=self.clinic,
            specialty='Medicine',
            qualification='MBBS, FCPS',
            consultation_fee='800.00',
        )
        self.doctor2 = Doctor.objects.create(
            user=self.doc2_user,
            clinic=self.clinic,
            specialty='Dermatology',
            qualification='MBBS, DDV',
            consultation_fee='700.00',
        )
        # Chamber hours: 4:00 PM - 10:00 PM (30 min slots -> serials 1..12)
        self.schedule = DoctorSchedule.objects.create(
            doctor=self.doctor,
            weekday=0,
            start_time=time(16, 0),
            end_time=time(22, 0),
            slot_minutes=30,
            room='401',
        )
        self.schedule2 = DoctorSchedule.objects.create(
            doctor=self.doctor2,
            weekday=0,
            start_time=time(16, 0),
            end_time=time(22, 0),
            slot_minutes=30,
            room='402',
        )

        self.patient1 = Patient.objects.create(
            user=self.user1,
            full_name='Rahim Uddin',
            phone='01711111111',
            date_of_birth=date(1995, 5, 10),
            gender='M',
        )
        self.patient2 = Patient.objects.create(
            user=self.user2,
            full_name='Salma Begum',
            phone='01722222222',
            date_of_birth=date(1994, 7, 20),
            gender='F',
        )
        self.target_monday = next_weekday(0)

    def assertNoDuplicateQueries(self, queries):
        sql_list = [q['sql'] for q in queries]
        duplicates = [sql for sql in set(sql_list) if sql_list.count(sql) > 1]
        self.assertEqual(duplicates, [], f'Duplicate SQL queries detected: {duplicates}')

    def test_patient_books_within_4pm_to_10pm_and_gets_auto_serial(self):
        self.client.force_authenticate(user=self.user1)
        res1 = self.client.post('/api/v1/appointments/', {
            'schedule': self.schedule.id,
            'date': self.target_monday.isoformat(),
            'start_time': '16:00:00',
            'reason': 'Fever',
        })
        self.assertEqual(res1.status_code, status.HTTP_201_CREATED)
        self.assertEqual(res1.data['serial'], 1)
        self.assertEqual(res1.data['status'], Appointment.BOOKED)

        self.client.force_authenticate(user=self.user2)
        res2 = self.client.post('/api/v1/appointments/', {
            'schedule': self.schedule.id,
            'date': self.target_monday.isoformat(),
            'start_time': '16:30:00',
        })
        self.assertEqual(res2.status_code, status.HTTP_201_CREATED)
        self.assertEqual(res2.data['serial'], 2)

    def test_booking_outside_doctor_hours_is_rejected(self):
        self.client.force_authenticate(user=self.user1)
        for invalid_time in ('15:30:00', '22:00:00', '16:10:00'):
            res = self.client.post('/api/v1/appointments/', {
                'schedule': self.schedule.id,
                'date': self.target_monday.isoformat(),
                'start_time': invalid_time,
            })
            self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)

    def test_booking_wrong_weekday_or_past_date_is_rejected(self):
        self.client.force_authenticate(user=self.user1)
        tuesday = self.target_monday + timedelta(days=1)
        res_day = self.client.post('/api/v1/appointments/', {
            'schedule': self.schedule.id,
            'date': tuesday.isoformat(),
            'start_time': '16:00:00',
        })
        self.assertEqual(res_day.status_code, status.HTTP_400_BAD_REQUEST)

        yesterday = timezone.localdate() - timedelta(days=1)
        res_past = self.client.post('/api/v1/appointments/', {
            'schedule': self.schedule.id,
            'date': yesterday.isoformat(),
            'start_time': '16:00:00',
        })
        self.assertEqual(res_past.status_code, status.HTTP_400_BAD_REQUEST)

    def test_two_patients_cannot_book_same_slot_at_same_time(self):
        self.client.force_authenticate(user=self.user1)
        first = self.client.post('/api/v1/appointments/', {
            'schedule': self.schedule.id,
            'date': self.target_monday.isoformat(),
            'start_time': '17:00:00',
        })
        self.assertEqual(first.status_code, status.HTTP_201_CREATED)
        self.assertEqual(first.data['serial'], 3)

        self.client.force_authenticate(user=self.user2)
        second = self.client.post('/api/v1/appointments/', {
            'schedule': self.schedule.id,
            'date': self.target_monday.isoformat(),
            'start_time': '17:00:00',
        })
        self.assertEqual(second.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(second.data['code'], 'slot_unavailable')
        self.assertIn('alternatives', second.data)
        self.assertTrue(len(second.data['alternatives']) > 0)

    def test_database_constraint_blocks_duplicate_active_slot(self):
        Appointment.objects.create(
            patient=self.patient1,
            doctor=self.doctor,
            clinic=self.clinic,
            schedule=self.schedule,
            date=self.target_monday,
            start_time=time(18, 0),
            serial=5,
            booked_by=self.user1,
        )
        with self.assertRaises(IntegrityError):
            Appointment.objects.create(
                patient=self.patient2,
                doctor=self.doctor,
                clinic=self.clinic,
                schedule=self.schedule,
                date=self.target_monday,
                start_time=time(18, 0),
                serial=5,
                booked_by=self.user2,
            )

    def test_same_patient_cannot_double_book_same_doctor_or_same_time(self):
        self.client.force_authenticate(user=self.user1)
        first = self.client.post('/api/v1/appointments/', {
            'schedule': self.schedule.id,
            'date': self.target_monday.isoformat(),
            'start_time': '16:00:00',
        })
        self.assertEqual(first.status_code, status.HTTP_201_CREATED)

        # Same doctor, different slot same day
        same_doc = self.client.post('/api/v1/appointments/', {
            'schedule': self.schedule.id,
            'date': self.target_monday.isoformat(),
            'start_time': '16:30:00',
        })
        self.assertEqual(same_doc.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(same_doc.data['code'], 'already_booked')

        # Different doctor, exact same date & time
        same_time = self.client.post('/api/v1/appointments/', {
            'schedule': self.schedule2.id,
            'date': self.target_monday.isoformat(),
            'start_time': '16:00:00',
        })
        self.assertEqual(same_time.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(same_time.data['code'], 'already_booked')

    def test_cancel_frees_slot_and_allows_rebooking(self):
        self.client.force_authenticate(user=self.user1)
        booked = self.client.post('/api/v1/appointments/', {
            'schedule': self.schedule.id,
            'date': self.target_monday.isoformat(),
            'start_time': '16:00:00',
        })
        self.assertEqual(booked.status_code, status.HTTP_201_CREATED)
        appt_id = booked.data['id']

        slots_taken = self.client.get(
            f'/api/v1/doctors/{self.doctor.id}/slots/?date={self.target_monday.isoformat()}'
        )
        self.assertEqual(slots_taken.data[0]['slots'][0]['status'], 'taken')

        cancelled = self.client.post(f'/api/v1/appointments/{appt_id}/cancel/', {
            'reason': 'Personal emergency',
        })
        self.assertEqual(cancelled.status_code, status.HTTP_200_OK)
        self.assertEqual(cancelled.data['status'], Appointment.CANCELLED)

        # Cancelling again returns 409
        again = self.client.post(f'/api/v1/appointments/{appt_id}/cancel/', {
            'reason': 'Again',
        })
        self.assertEqual(again.status_code, status.HTTP_409_CONFLICT)

        # Slot is free again
        slots_free = self.client.get(
            f'/api/v1/doctors/{self.doctor.id}/slots/?date={self.target_monday.isoformat()}'
        )
        self.assertEqual(slots_free.data[0]['slots'][0]['status'], 'available')

        # Another patient can now take the exact same slot & serial
        self.client.force_authenticate(user=self.user2)
        rebooked = self.client.post('/api/v1/appointments/', {
            'schedule': self.schedule.id,
            'date': self.target_monday.isoformat(),
            'start_time': '16:00:00',
        })
        self.assertEqual(rebooked.status_code, status.HTTP_201_CREATED)
        self.assertEqual(rebooked.data['serial'], 1)

    def test_patient_cannot_cancel_another_patients_appointment(self):
        self.client.force_authenticate(user=self.user1)
        booked = self.client.post('/api/v1/appointments/', {
            'schedule': self.schedule.id,
            'date': self.target_monday.isoformat(),
            'start_time': '16:00:00',
        })
        appt_id = booked.data['id']

        self.client.force_authenticate(user=self.user2)
        res = self.client.post(f'/api/v1/appointments/{appt_id}/cancel/', {'reason': 'Nope'})
        self.assertEqual(res.status_code, status.HTTP_404_NOT_FOUND)

    def test_user_without_patient_profile_gets_clear_error(self):
        self.client.force_authenticate(user=self.user_no_profile)
        res = self.client.post('/api/v1/appointments/', {
            'schedule': self.schedule.id,
            'date': self.target_monday.isoformat(),
            'start_time': '16:00:00',
        })
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(res.data['code'], 'patient_profile_required')

    def test_appointment_endpoints_optimized_with_no_duplicate_queries(self):
        for idx in range(5):
            p = Patient.objects.create(
                full_name=f'Walkin {idx}',
                phone=f'0179999000{idx}',
                date_of_birth=date(1990, 2, idx + 1),
                gender='M',
            )
            Appointment.objects.create(
                patient=p,
                doctor=self.doctor,
                clinic=self.clinic,
                schedule=self.schedule,
                date=self.target_monday,
                start_time=time(16 + (idx // 2), 30 * (idx % 2)),
                serial=idx + 1,
                booked_by=self.admin,
            )

        # List appointments: constant queries (count + select), zero duplicates
        self.client.force_authenticate(user=self.admin)
        with CaptureQueriesContext(connection) as ctx:
            res = self.client.get('/api/v1/appointments/')
            self.assertEqual(res.status_code, status.HTTP_200_OK)
            self.assertEqual(len(res.data['results']), 5)
        self.assertLessEqual(len(ctx), 2)
        self.assertNoDuplicateQueries(ctx)

        # Live doctor slots with booked appointments: <= 3 queries, zero duplicates
        with CaptureQueriesContext(connection) as ctx:
            res_slots = self.client.get(
                f'/api/v1/doctors/{self.doctor.id}/slots/?date={self.target_monday.isoformat()}'
            )
            self.assertEqual(res_slots.status_code, status.HTTP_200_OK)
        self.assertLessEqual(len(ctx), 3)
        self.assertNoDuplicateQueries(ctx)

        # Book appointment: zero duplicate queries
        self.client.force_authenticate(user=self.user1)
        with CaptureQueriesContext(connection) as ctx:
            res_book = self.client.post('/api/v1/appointments/', {
                'schedule': self.schedule.id,
                'date': self.target_monday.isoformat(),
                'start_time': '20:00:00',
            })
            self.assertEqual(res_book.status_code, status.HTTP_201_CREATED)
        self.assertNoDuplicateQueries(ctx)

        # Cancel appointment: zero duplicate queries
        appt_id = res_book.data['id']
        with CaptureQueriesContext(connection) as ctx:
            res_cancel = self.client.post(f'/api/v1/appointments/{appt_id}/cancel/', {
                'reason': 'Changed plan',
            })
            self.assertEqual(res_cancel.status_code, status.HTTP_200_OK)
        self.assertNoDuplicateQueries(ctx)
