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
        res1 = self.client.post('/api/appointments/', {
            'schedule': self.schedule.id,
            'date': self.target_monday.isoformat(),
            'start_time': '16:00:00',
            'reason': 'Fever',
        })
        self.assertEqual(res1.status_code, status.HTTP_201_CREATED)
        self.assertEqual(res1.data['serial'], 1)
        self.assertEqual(res1.data['status'], Appointment.BOOKED)

        self.client.force_authenticate(user=self.user2)
        res2 = self.client.post('/api/appointments/', {
            'schedule': self.schedule.id,
            'date': self.target_monday.isoformat(),
            'start_time': '16:30:00',
        })
        self.assertEqual(res2.status_code, status.HTTP_201_CREATED)
        self.assertEqual(res2.data['serial'], 2)

    def test_booking_outside_doctor_hours_is_rejected(self):
        self.client.force_authenticate(user=self.user1)
        for invalid_time in ('15:30:00', '22:00:00', '16:10:00'):
            res = self.client.post('/api/appointments/', {
                'schedule': self.schedule.id,
                'date': self.target_monday.isoformat(),
                'start_time': invalid_time,
            })
            self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)

    def test_booking_wrong_weekday_or_past_date_is_rejected(self):
        self.client.force_authenticate(user=self.user1)
        tuesday = self.target_monday + timedelta(days=1)
        res_day = self.client.post('/api/appointments/', {
            'schedule': self.schedule.id,
            'date': tuesday.isoformat(),
            'start_time': '16:00:00',
        })
        self.assertEqual(res_day.status_code, status.HTTP_400_BAD_REQUEST)

        yesterday = timezone.localdate() - timedelta(days=1)
        res_past = self.client.post('/api/appointments/', {
            'schedule': self.schedule.id,
            'date': yesterday.isoformat(),
            'start_time': '16:00:00',
        })
        self.assertEqual(res_past.status_code, status.HTTP_400_BAD_REQUEST)

    def test_two_patients_cannot_book_same_slot_at_same_time(self):
        self.client.force_authenticate(user=self.user1)
        first = self.client.post('/api/appointments/', {
            'schedule': self.schedule.id,
            'date': self.target_monday.isoformat(),
            'start_time': '17:00:00',
        })
        self.assertEqual(first.status_code, status.HTTP_201_CREATED)
        self.assertEqual(first.data['serial'], 3)

        self.client.force_authenticate(user=self.user2)
        second = self.client.post('/api/appointments/', {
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
        first = self.client.post('/api/appointments/', {
            'schedule': self.schedule.id,
            'date': self.target_monday.isoformat(),
            'start_time': '16:00:00',
        })
        self.assertEqual(first.status_code, status.HTTP_201_CREATED)

        # Same doctor, different slot same day
        same_doc = self.client.post('/api/appointments/', {
            'schedule': self.schedule.id,
            'date': self.target_monday.isoformat(),
            'start_time': '16:30:00',
        })
        self.assertEqual(same_doc.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(same_doc.data['code'], 'already_booked')

        # Different doctor, exact same date & time
        same_time = self.client.post('/api/appointments/', {
            'schedule': self.schedule2.id,
            'date': self.target_monday.isoformat(),
            'start_time': '16:00:00',
        })
        self.assertEqual(same_time.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(same_time.data['code'], 'already_booked')

    def test_same_day_visits_to_different_doctors_only_need_different_times(self):
        self.schedule2.slot_minutes = 45  # 16:00, 16:45, 17:30: crosses the 30 minute slots of the first doctor
        self.schedule2.save()
        self.client.force_authenticate(user=self.user1)
        day = self.target_monday.isoformat()

        def book(schedule, start_time):
            return self.client.post('/api/appointments/', {
                'schedule': schedule.id, 'date': day, 'start_time': start_time,
            })

        self.assertEqual(book(self.schedule, '17:00:00').status_code, status.HTTP_201_CREATED)
        crossing = book(self.schedule2, '16:45:00')
        self.assertEqual(crossing.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(crossing.data['code'], 'already_booked')

        # The times this patient cannot use are marked, for this patient only
        def busy():
            res = self.client.get(f'/api/doctors/{self.doctor2.id}/slots/?date={day}')
            return [f"{s['start_time']}"[:5] for s in res.data[0]['slots'] if s['status'] == 'own_visit']

        self.assertEqual(busy(), ['16:45'])
        self.client.force_authenticate(user=self.user2)
        self.assertEqual(busy(), [])
        self.client.force_authenticate(user=None)
        self.assertEqual(busy(), [])

        self.client.force_authenticate(user=self.user1)
        second = book(self.schedule2, '17:30:00')  # right after the first visit ends
        self.assertEqual(second.status_code, status.HTTP_201_CREATED)
        moved = self.client.post(f"/api/appointments/{second.data['id']}/reschedule/", {
            'schedule': self.schedule2.id, 'date': day, 'start_time': '16:45:00',
        })
        self.assertEqual(moved.status_code, status.HTTP_409_CONFLICT)
        moved = self.client.post(f"/api/appointments/{second.data['id']}/reschedule/", {
            'schedule': self.schedule2.id, 'date': day, 'start_time': '18:15:00',
        })
        self.assertEqual(moved.status_code, status.HTTP_200_OK)

    def test_cancel_frees_slot_and_allows_rebooking(self):
        self.client.force_authenticate(user=self.user1)
        booked = self.client.post('/api/appointments/', {
            'schedule': self.schedule.id,
            'date': self.target_monday.isoformat(),
            'start_time': '16:00:00',
        })
        self.assertEqual(booked.status_code, status.HTTP_201_CREATED)
        appt_id = booked.data['id']

        slots_taken = self.client.get(
            f'/api/doctors/{self.doctor.id}/slots/?date={self.target_monday.isoformat()}'
        )
        self.assertEqual(slots_taken.data[0]['slots'][0]['status'], 'taken')

        cancelled = self.client.post(f'/api/appointments/{appt_id}/cancel/', {
            'reason': 'Personal emergency',
        })
        self.assertEqual(cancelled.status_code, status.HTTP_200_OK)
        self.assertEqual(cancelled.data['status'], Appointment.CANCELLED)

        # Cancelling again returns 409
        again = self.client.post(f'/api/appointments/{appt_id}/cancel/', {
            'reason': 'Again',
        })
        self.assertEqual(again.status_code, status.HTTP_409_CONFLICT)

        # Slot is free again
        slots_free = self.client.get(
            f'/api/doctors/{self.doctor.id}/slots/?date={self.target_monday.isoformat()}'
        )
        self.assertEqual(slots_free.data[0]['slots'][0]['status'], 'available')

        # Another patient can now take the exact same slot & serial
        self.client.force_authenticate(user=self.user2)
        rebooked = self.client.post('/api/appointments/', {
            'schedule': self.schedule.id,
            'date': self.target_monday.isoformat(),
            'start_time': '16:00:00',
        })
        self.assertEqual(rebooked.status_code, status.HTTP_201_CREATED)
        self.assertEqual(rebooked.data['serial'], 1)

    def test_patient_cannot_cancel_another_patients_appointment(self):
        self.client.force_authenticate(user=self.user1)
        booked = self.client.post('/api/appointments/', {
            'schedule': self.schedule.id,
            'date': self.target_monday.isoformat(),
            'start_time': '16:00:00',
        })
        appt_id = booked.data['id']

        self.client.force_authenticate(user=self.user2)
        res = self.client.post(f'/api/appointments/{appt_id}/cancel/', {'reason': 'Nope'})
        self.assertEqual(res.status_code, status.HTTP_404_NOT_FOUND)

    def test_user_without_patient_profile_gets_clear_error(self):
        self.client.force_authenticate(user=self.user_no_profile)
        res = self.client.post('/api/appointments/', {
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
            res = self.client.get('/api/appointments/')
            self.assertEqual(res.status_code, status.HTTP_200_OK)
            self.assertEqual(len(res.data['results']), 5)
        self.assertLessEqual(len(ctx), 2)
        self.assertNoDuplicateQueries(ctx)

        # Live doctor slots with booked appointments & leaves: <= 4 queries, zero duplicates
        with CaptureQueriesContext(connection) as ctx:
            res_slots = self.client.get(
                f'/api/doctors/{self.doctor.id}/slots/?date={self.target_monday.isoformat()}'
            )
            self.assertEqual(res_slots.status_code, status.HTTP_200_OK)
        self.assertLessEqual(len(ctx), 4)
        self.assertNoDuplicateQueries(ctx)

        # Book appointment: zero duplicate queries
        self.client.force_authenticate(user=self.user1)
        with CaptureQueriesContext(connection) as ctx:
            res_book = self.client.post('/api/appointments/', {
                'schedule': self.schedule.id,
                'date': self.target_monday.isoformat(),
                'start_time': '20:00:00',
            })
            self.assertEqual(res_book.status_code, status.HTTP_201_CREATED)
        self.assertNoDuplicateQueries(ctx)

        # Cancel appointment: zero duplicate queries
        appt_id = res_book.data['id']
        with CaptureQueriesContext(connection) as ctx:
            res_cancel = self.client.post(f'/api/appointments/{appt_id}/cancel/', {
                'reason': 'Changed plan',
            })
            self.assertEqual(res_cancel.status_code, status.HTTP_200_OK)
        self.assertNoDuplicateQueries(ctx)


class QueueAPITests(APITestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.admin = User.objects.create_superuser(
            email='admin@sebasetu.com',
            password='Password123!',
            first_name='Admin',
            last_name='User',
        )
        self.staff = User.objects.create_user(
            email='staff@sebasetu.com',
            password='Password123!',
            first_name='Desk',
            last_name='Staff',
            role=User.STAFF,
        )
        self.doc_a_user = User.objects.create_user(
            email='dr.a@sebasetu.com',
            password='Password123!',
            first_name='Doctor',
            last_name='Alpha',
            role=User.DOCTOR,
        )
        self.doc_b_user = User.objects.create_user(
            email='dr.b@sebasetu.com',
            password='Password123!',
            first_name='Doctor',
            last_name='Beta',
            role=User.DOCTOR,
        )
        self.clinic = Clinic.objects.create(
            name='SebaSetu Dhanmondi',
            code='DHN',
            address='Road 27',
            phone='01700000001',
        )
        self.doc_a = Doctor.objects.create(
            user=self.doc_a_user,
            clinic=self.clinic,
            specialty='Medicine',
            qualification='MBBS',
            consultation_fee='700.00',
        )
        self.doc_b = Doctor.objects.create(
            user=self.doc_b_user,
            clinic=self.clinic,
            specialty='Cardiology',
            qualification='MBBS, MD',
            consultation_fee='900.00',
        )
        self.sched_a = DoctorSchedule.objects.create(
            doctor=self.doc_a,
            weekday=self.today.weekday(),
            start_time=time(16, 0),
            end_time=time(22, 0),
            slot_minutes=30,
            room='101',
        )
        self.sched_b = DoctorSchedule.objects.create(
            doctor=self.doc_b,
            weekday=self.today.weekday(),
            start_time=time(16, 0),
            end_time=time(22, 0),
            slot_minutes=30,
            room='102',
        )

        self.patients_a = []
        self.appts_a = []
        for idx in range(3):
            u = User.objects.create_user(
                email=f'pa{idx}@sebasetu.com',
                password='Password123!',
                role=User.PATIENT,
            )
            p = Patient.objects.create(
                user=u,
                full_name=f'Patient A{idx + 1}',
                phone=f'0171000000{idx}',
                date_of_birth=date(1992, 1, idx + 1),
                gender='M',
            )
            a = Appointment.objects.create(
                patient=p,
                doctor=self.doc_a,
                clinic=self.clinic,
                schedule=self.sched_a,
                date=self.today,
                start_time=time(16 + (idx // 2), 30 * (idx % 2)),
                serial=idx + 1,
                booked_by=u,
            )
            self.patients_a.append((u, p))
            self.appts_a.append(a)

        self.patients_b = []
        self.appts_b = []
        for idx in range(3):
            u = User.objects.create_user(
                email=f'pb{idx}@sebasetu.com',
                password='Password123!',
                role=User.PATIENT,
            )
            p = Patient.objects.create(
                user=u,
                full_name=f'Patient B{idx + 1}',
                phone=f'0172000000{idx}',
                date_of_birth=date(1993, 1, idx + 1),
                gender='F',
            )
            a = Appointment.objects.create(
                patient=p,
                doctor=self.doc_b,
                clinic=self.clinic,
                schedule=self.sched_b,
                date=self.today,
                start_time=time(16 + (idx // 2), 30 * (idx % 2)),
                serial=idx + 1,
                booked_by=u,
            )
            self.patients_b.append((u, p))
            self.appts_b.append(a)

    def assertNoDuplicateQueries(self, queries):
        sql_list = [q['sql'] for q in queries]
        duplicates = [sql for sql in set(sql_list) if sql_list.count(sql) > 1]
        self.assertEqual(duplicates, [], f'Duplicate SQL queries detected: {duplicates}')

    def test_multiple_doctors_independent_now_serving_and_patient_live_serial(self):
        # Staff checks in all 3 patients for Doctor A and Doctor B
        self.client.force_authenticate(user=self.staff)
        for appt in self.appts_a + self.appts_b:
            res = self.client.post(f'/api/appointments/{appt.id}/check_in/')
            self.assertEqual(res.status_code, status.HTTP_200_OK)
            self.assertEqual(res.data['status'], Appointment.CHECKED_IN)

        # Doctor A calls serial 1
        self.client.force_authenticate(user=self.doc_a_user)
        call_a1 = self.client.post(f'/api/queues/{self.sched_a.id}/call_next/')
        self.assertEqual(call_a1.status_code, status.HTTP_200_OK)
        self.assertEqual(call_a1.data['serial'], 1)
        self.assertEqual(call_a1.data['status'], Appointment.IN_CONSULTATION)

        # Doctor A cannot call next while serial 1 is still in consultation
        blocked = self.client.post(f'/api/queues/{self.sched_a.id}/call_next/')
        self.assertEqual(blocked.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(blocked.data['code'], 'consultation_open')

        # Doctor B calls serial 1, completes it, and calls serial 2
        self.client.force_authenticate(user=self.doc_b_user)
        call_b1 = self.client.post(f'/api/queues/{self.sched_b.id}/call_next/')
        self.assertEqual(call_b1.status_code, status.HTTP_200_OK)
        done_b1 = self.client.post(f'/api/appointments/{self.appts_b[0].id}/complete/')
        self.assertEqual(done_b1.status_code, status.HTTP_200_OK)
        self.assertEqual(done_b1.data['status'], Appointment.COMPLETED)
        call_b2 = self.client.post(f'/api/queues/{self.sched_b.id}/call_next/')
        self.assertEqual(call_b2.status_code, status.HTTP_200_OK)
        self.assertEqual(call_b2.data['serial'], 2)

        # Patient #3 of Doctor A checks live status: my_serial=3, now_serving=1, ahead=2
        self.client.force_authenticate(user=self.patients_a[2][0])
        with CaptureQueriesContext(connection) as ctx:
            live_a3 = self.client.get(f'/api/appointments/{self.appts_a[2].id}/live/')
            self.assertEqual(live_a3.status_code, status.HTTP_200_OK)
        self.assertEqual(live_a3.data['my_serial'], 3)
        self.assertEqual(live_a3.data['now_serving'], 1)
        self.assertEqual(live_a3.data['ahead'], 2)
        self.assertLessEqual(len(ctx), 2)
        self.assertNoDuplicateQueries(ctx)

        # Patient #3 of Doctor B checks live status: my_serial=3, now_serving=2, ahead=1
        self.client.force_authenticate(user=self.patients_b[2][0])
        live_b3 = self.client.get(f'/api/appointments/{self.appts_b[2].id}/live/')
        self.assertEqual(live_b3.status_code, status.HTTP_200_OK)
        self.assertEqual(live_b3.data['my_serial'], 3)
        self.assertEqual(live_b3.data['now_serving'], 2)
        self.assertEqual(live_b3.data['ahead'], 1)

        # Public queues overview shows EACH doctor's current now_serving in <= 2 queries!
        self.client.force_authenticate(user=None)
        with CaptureQueriesContext(connection) as ctx:
            overview = self.client.get('/api/queues/')
            self.assertEqual(overview.status_code, status.HTTP_200_OK)
        self.assertLessEqual(len(ctx), 2)
        self.assertNoDuplicateQueries(ctx)
        by_sched = {row['id']: row for row in overview.data}
        self.assertEqual(by_sched[self.sched_a.id]['now_serving'], 1)
        self.assertEqual(by_sched[self.sched_b.id]['now_serving'], 2)

        # Public display screen shows serials only (no patient names) in <= 2 queries
        with CaptureQueriesContext(connection) as ctx:
            display = self.client.get(f'/api/queues/{self.sched_a.id}/display/')
            self.assertEqual(display.status_code, status.HTTP_200_OK)
        self.assertEqual(display.data['now_serving'], 1)
        self.assertEqual(display.data['next_serials'], [2, 3])
        self.assertLessEqual(len(ctx), 2)
        self.assertNoDuplicateQueries(ctx)

    def test_patients_two_serials_away_are_told_once_even_before_they_arrive(self):
        self.client.force_authenticate(user=self.staff)
        self.client.post(f'/api/appointments/{self.appts_a[0].id}/check_in/')

        def titles(index):
            return list(self.patients_a[index][1].notifications.values_list('title', flat=True))

        # Serials 2 and 3 are booked but not at the hospital yet
        self.client.force_authenticate(user=self.doc_a_user)
        for _ in range(2):
            self.client.post(f'/api/queues/{self.sched_a.id}/call_next/')
            self.client.post(f'/api/appointments/{self.appts_a[0].id}/skip/')
        self.assertEqual(titles(0).count('It is your turn'), 2)
        for index in (1, 2):
            self.assertEqual(titles(index).count('Your turn is near'), 1)

    def test_skip_requeues_absent_patient_and_marks_no_show_after_three_misses(self):
        self.client.force_authenticate(user=self.staff)
        for appt in self.appts_a[:2]:
            self.client.post(f'/api/appointments/{appt.id}/check_in/')

        self.client.force_authenticate(user=self.doc_a_user)
        # Call serial 1, skip once -> requeued behind serial 2
        self.client.post(f'/api/queues/{self.sched_a.id}/call_next/')
        skip1 = self.client.post(f'/api/appointments/{self.appts_a[0].id}/skip/')
        self.assertEqual(skip1.status_code, status.HTTP_200_OK)
        self.assertEqual(skip1.data['status'], Appointment.CHECKED_IN)
        self.assertEqual(skip1.data['missed_calls'], 1)

        # Next call now picks serial 2
        call2 = self.client.post(f'/api/queues/{self.sched_a.id}/call_next/')
        self.assertEqual(call2.data['serial'], 2)
        self.client.post(f'/api/appointments/{self.appts_a[1].id}/complete/')

        # Call serial 1 again twice more -> 3rd skip marks NO_SHOW
        self.client.post(f'/api/queues/{self.sched_a.id}/call_next/')
        self.client.post(f'/api/appointments/{self.appts_a[0].id}/skip/')
        self.client.post(f'/api/queues/{self.sched_a.id}/call_next/')
        skip3 = self.client.post(f'/api/appointments/{self.appts_a[0].id}/skip/')
        self.assertEqual(skip3.status_code, status.HTTP_200_OK)
        self.assertEqual(skip3.data['status'], Appointment.NO_SHOW)

    def test_queue_rbac_enforced_between_doctors_staff_and_patients(self):
        # Patient cannot check_in or call_next
        self.client.force_authenticate(user=self.patients_a[0][0])
        self.assertEqual(
            self.client.post(f'/api/appointments/{self.appts_a[0].id}/check_in/').status_code,
            status.HTTP_403_FORBIDDEN,
        )
        self.assertEqual(
            self.client.post(f'/api/queues/{self.sched_a.id}/call_next/').status_code,
            status.HTTP_403_FORBIDDEN,
        )

        # Staff checks in Doctor A's patient, but cannot call_next
        self.client.force_authenticate(user=self.staff)
        self.assertEqual(
            self.client.post(f'/api/appointments/{self.appts_a[0].id}/check_in/').status_code,
            status.HTTP_200_OK,
        )
        self.assertEqual(
            self.client.post(f'/api/queues/{self.sched_a.id}/call_next/').status_code,
            status.HTTP_403_FORBIDDEN,
        )

        # Doctor B cannot call_next on Doctor A's schedule
        self.client.force_authenticate(user=self.doc_b_user)
        self.assertEqual(
            self.client.post(f'/api/queues/{self.sched_a.id}/call_next/').status_code,
            status.HTTP_404_NOT_FOUND,
        )

