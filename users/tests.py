from datetime import date, time, timedelta

from django.contrib import admin as django_admin
from django.contrib.auth import get_user_model
from django.db import connection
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


class RBACTests(APITestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(
            email='admin@sebasetu.com',
            password='Password123!',
            first_name='Super',
            last_name='Admin',
        )
        self.staff = User.objects.create_user(
            email='staff@sebasetu.com',
            password='Password123!',
            first_name='Desk',
            last_name='Staff',
            role=User.STAFF,
        )
        self.doctor_user = User.objects.create_user(
            email='doctor@sebasetu.com',
            password='Password123!',
            first_name='Arif',
            last_name='Hossain',
            role=User.DOCTOR,
        )
        self.patient_user = User.objects.create_user(
            email='patient@sebasetu.com',
            password='Password123!',
            first_name='Jamal',
            last_name='Uddin',
            role=User.PATIENT,
        )
        self.other_patient_user = User.objects.create_user(
            email='other@sebasetu.com',
            password='Password123!',
            first_name='Kamal',
            last_name='Hasan',
            role=User.PATIENT,
        )

        self.clinic = Clinic.objects.create(
            name='SebaSetu Main',
            code='MAIN',
            address='Dhaka',
            phone='01700000001',
        )
        self.doctor = Doctor.objects.create(
            user=self.doctor_user,
            clinic=self.clinic,
            specialty='Medicine',
            qualification='MBBS',
            consultation_fee='600.00',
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
            full_name='Jamal Uddin',
            phone='01711111111',
            date_of_birth=date(1995, 1, 1),
            gender='M',
        )
        self.other_patient = Patient.objects.create(
            user=self.other_patient_user,
            full_name='Kamal Hasan',
            phone='01722222222',
            date_of_birth=date(1996, 2, 2),
            gender='M',
        )
        self.target_monday = next_weekday(0)

    def assertNoDuplicateQueries(self, queries):
        sql_list = [q['sql'] for q in queries]
        duplicates = [sql for sql in set(sql_list) if sql_list.count(sql) > 1]
        self.assertEqual(duplicates, [], f'Duplicate SQL queries detected: {duplicates}')

    def test_public_registration_always_creates_patient_role(self):
        res = self.client.post('/api/v1/auth/users/', {
            'email': 'newuser@sebasetu.com',
            'password': 'StrongPassword123!',
            'first_name': 'New',
            'last_name': 'User',
            'role': User.ADMIN,
        })
        self.assertEqual(res.status_code, status.HTTP_201_CREATED)
        created = User.objects.get(email='newuser@sebasetu.com')
        self.assertEqual(created.role, User.PATIENT)
        self.assertFalse(created.is_staff)
        self.assertFalse(created.is_superuser)

    def test_user_cannot_escalate_role_via_me_endpoint(self):
        self.client.force_authenticate(user=self.patient_user)
        me = self.client.get('/api/v1/auth/users/me/')
        self.assertEqual(me.status_code, status.HTTP_200_OK)
        self.assertEqual(me.data['role'], User.PATIENT)

        patch = self.client.patch('/api/v1/auth/users/me/', {'role': User.DOCTOR})
        self.assertEqual(patch.status_code, status.HTTP_200_OK)
        self.patient_user.refresh_from_db()
        self.assertEqual(self.patient_user.role, User.PATIENT)

    def test_admin_panel_exposes_role_for_creating_doctors_and_staff(self):
        user_admin = django_admin.site._registry[User]
        self.assertIn('role', user_admin.list_display)
        self.assertIn('role', user_admin.list_filter)
        add_fields = [f for _, opts in user_admin.add_fieldsets for f in opts['fields']]
        self.assertIn('role', add_fields)

    def test_staff_and_doctor_cannot_manage_clinics_doctors_or_schedules(self):
        for user in (self.patient_user, self.doctor_user, self.staff):
            self.client.force_authenticate(user=user)
            res = self.client.post('/api/v1/clinics/', {
                'name': f'Unauthorized {user.role}',
                'code': f'U{user.id}',
                'address': 'Dhaka',
                'phone': '01799999999',
            })
            self.assertEqual(res.status_code, status.HTTP_403_FORBIDDEN)

    def test_staff_can_register_walkin_patient_and_book_appointment(self):
        self.client.force_authenticate(user=self.staff)
        pat_res = self.client.post('/api/v1/patients/', {
            'full_name': 'Walkin Patient',
            'phone': '01755555555',
            'date_of_birth': '1990-05-05',
            'gender': 'F',
        })
        self.assertEqual(pat_res.status_code, status.HTTP_201_CREATED)
        self.assertIsNone(pat_res.data['user_email'])

        pat_res2 = self.client.post('/api/v1/patients/', {
            'full_name': 'Walkin Patient 2',
            'phone': '01755555556',
            'date_of_birth': '1991-06-06',
            'gender': 'M',
        })
        self.assertEqual(pat_res2.status_code, status.HTTP_201_CREATED)

        appt_res = self.client.post('/api/v1/appointments/', {
            'patient': pat_res.data['id'],
            'schedule': self.schedule.id,
            'date': self.target_monday.isoformat(),
            'start_time': '16:00:00',
        })
        self.assertEqual(appt_res.status_code, status.HTTP_201_CREATED)
        self.assertEqual(appt_res.data['serial'], 1)

    def test_doctor_only_sees_patients_with_their_appointments_and_cannot_book(self):
        Appointment.objects.create(
            patient=self.patient,
            doctor=self.doctor,
            clinic=self.clinic,
            schedule=self.schedule,
            date=self.target_monday,
            start_time=time(16, 0),
            serial=1,
            booked_by=self.patient_user,
        )
        self.client.force_authenticate(user=self.doctor_user)
        with CaptureQueriesContext(connection) as ctx:
            res = self.client.get('/api/v1/patients/')
            self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertEqual([item['id'] for item in res.data['results']], [self.patient.id])
        self.assertNoDuplicateQueries(ctx)

        book_res = self.client.post('/api/v1/appointments/', {
            'patient': self.patient.id,
            'schedule': self.schedule.id,
            'date': self.target_monday.isoformat(),
            'start_time': '16:30:00',
        })
        self.assertEqual(book_res.status_code, status.HTTP_403_FORBIDDEN)
