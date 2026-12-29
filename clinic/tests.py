from datetime import date, time, timedelta

from django.contrib.auth import get_user_model
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from clinic.models import Branch, Clinic, Doctor, DoctorSchedule

User = get_user_model()


def next_weekday(weekday):
    today = timezone.localdate()
    days_ahead = (weekday - today.weekday()) % 7
    if days_ahead == 0:
        days_ahead = 7
    return today + timedelta(days=days_ahead)


class ClinicAPITests(APITestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(
            email='admin@sebasetu.com',
            password='Password123!',
            first_name='Site',
            last_name='Admin',
        )
        self.patient_user = User.objects.create_user(
            email='patient@sebasetu.com',
            password='Password123!',
            first_name='Karim',
            last_name='Mia',
        )
        self.doctor_user = User.objects.create_user(
            email='dr.rahman@sebasetu.com',
            password='Password123!',
            first_name='Atiqur',
            last_name='Rahman',
        )
        self.clinic = Clinic.objects.create(
            name='SebaSetu Dhanmondi',
            code='DHN',
            address='Road 27, Dhanmondi, Dhaka',
            phone='01711000001',
        )
        self.doctor = Doctor.objects.create(
            user=self.doctor_user,
            clinic=self.clinic,
            specialty='Cardiology',
            qualification='MBBS, FCPS',
            consultation_fee='800.00',
        )
        self.schedule = DoctorSchedule.objects.create(
            doctor=self.doctor,
            weekday=0,
            start_time=time(16, 0),
            end_time=time(22, 0),
            slot_minutes=30,
            room='301',
        )

    def assertNoDuplicateQueries(self, queries):
        sql_list = [q['sql'] for q in queries]
        duplicates = [sql for sql in set(sql_list) if sql_list.count(sql) > 1]
        self.assertEqual(duplicates, [], f'Duplicate SQL queries detected: {duplicates}')

    def test_public_can_list_clinics_with_doctor_count(self):
        response = self.client.get('/api/v1/clinics/')
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        results = response.data['results']
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]['name'], 'SebaSetu Dhanmondi')
        self.assertEqual(results[0]['doctor_count'], 1)

    def test_non_admin_cannot_create_clinic(self):
        self.client.force_authenticate(user=self.patient_user)
        response = self.client.post('/api/v1/clinics/', {
            'name': 'SebaSetu Uttara',
            'code': 'UTR',
            'address': 'Sector 7, Uttara',
            'phone': '01711000002',
        })
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_admin_can_create_clinic_and_doctor_under_clinic(self):
        self.client.force_authenticate(user=self.admin)
        clinic_res = self.client.post('/api/v1/clinics/', {
            'name': 'SebaSetu Uttara',
            'code': 'UTR',
            'address': 'Sector 7, Uttara',
            'phone': '01711000002',
        })
        self.assertEqual(clinic_res.status_code, status.HTTP_201_CREATED)
        self.assertTrue(clinic_res.data['is_active'])

        doc_user = User.objects.create_user(
            email='dr.nasrin@sebasetu.com',
            password='Password123!',
            first_name='Nasrin',
            last_name='Sultana',
        )
        doc_res = self.client.post('/api/v1/doctors/', {
            'user': doc_user.id,
            'clinic': clinic_res.data['id'],
            'specialty': 'Medicine',
            'qualification': 'MBBS, MD',
            'consultation_fee': '700.00',
        })
        self.assertEqual(doc_res.status_code, status.HTTP_201_CREATED)
        self.assertTrue(doc_res.data['is_active'])
        self.assertEqual(doc_res.data['clinic_name'], 'SebaSetu Uttara')

    def test_doctor_branch_must_belong_to_doctor_clinic(self):
        own = Branch.objects.create(clinic=self.clinic, name='Own', code='OWN', address='Dhaka', phone='01700000901')
        other_clinic = Clinic.objects.create(name='Other Clinic', code='OTH', address='Dhaka', phone='01700000902')
        other = Branch.objects.create(
            clinic=other_clinic, name='Other', code='OBR', address='Dhaka', phone='01700000903',
        )
        self.client.force_authenticate(user=self.admin)
        doctor_url = f'/api/v1/doctors/{self.doctor.id}/'

        self.assertEqual(self.client.patch(doctor_url, {'branch': other.id}).status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(self.client.patch(doctor_url, {'branch': own.id}).status_code, status.HTTP_200_OK)
        self.assertEqual(
            self.client.patch(doctor_url, {'clinic': other_clinic.id}).status_code, status.HTTP_400_BAD_REQUEST,
        )
        self.assertEqual(
            self.client.patch(f'/api/v1/branches/{own.id}/', {'clinic': other_clinic.id}).status_code,
            status.HTTP_400_BAD_REQUEST,
        )

        new_user = get_user_model().objects.create_user(
            email='branch.doctor@example.com', password='StrongPass123!', role='DOCTOR',
        )
        payload = {
            'user': new_user.id, 'clinic': other_clinic.id, 'branch': other.id,
            'specialty': 'ENT', 'qualification': 'MBBS', 'consultation_fee': '500.00',
        }
        nested_url = f'/api/v1/clinics/{self.clinic.id}/doctors/'
        self.assertEqual(self.client.post(nested_url, payload).status_code, status.HTTP_400_BAD_REQUEST)
        payload['branch'] = own.id
        self.assertEqual(self.client.post(nested_url, payload).status_code, status.HTTP_201_CREATED)

    def test_nested_clinic_doctors_endpoint_lists_only_that_clinic(self):
        other_clinic = Clinic.objects.create(
            name='SebaSetu Mirpur',
            code='MRP',
            address='Mirpur 10',
            phone='01711000003',
        )
        other_user = User.objects.create_user(
            email='dr.hasan@sebasetu.com',
            password='Password123!',
            first_name='Mahmudul',
            last_name='Hasan',
        )
        Doctor.objects.create(
            user=other_user,
            clinic=other_clinic,
            specialty='Orthopedics',
            qualification='MBBS, MS',
            consultation_fee='900.00',
        )

        res = self.client.get(f'/api/v1/clinics/{self.clinic.id}/doctors/')
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertEqual(len(res.data['results']), 1)
        self.assertEqual(res.data['results'][0]['id'], self.doctor.id)

    def test_create_schedule_rejects_overlap_with_409(self):
        self.client.force_authenticate(user=self.admin)
        res = self.client.post('/api/v1/schedules/', {
            'doctor': self.doctor.id,
            'weekday': 0,
            'start_time': '18:00:00',
            'end_time': '21:00:00',
            'slot_minutes': 15,
            'room': '302',
        })
        self.assertEqual(res.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(res.data['code'], 'schedule_overlap')

    def test_create_schedule_rejects_end_before_start(self):
        self.client.force_authenticate(user=self.admin)
        res = self.client.post('/api/v1/schedules/', {
            'doctor': self.doctor.id,
            'weekday': 2,
            'start_time': '22:00:00',
            'end_time': '16:00:00',
            'slot_minutes': 15,
        })
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)

    def test_create_non_overlapping_schedule_same_day_succeeds(self):
        self.client.force_authenticate(user=self.admin)
        res = self.client.post('/api/v1/schedules/', {
            'doctor': self.doctor.id,
            'weekday': 0,
            'start_time': '10:00:00',
            'end_time': '13:00:00',
            'slot_minutes': 30,
            'room': '301',
        })
        self.assertEqual(res.status_code, status.HTTP_201_CREATED)

    def test_doctor_slots_returns_serial_grid_for_4pm_to_10pm(self):
        target_monday = next_weekday(0)
        res = self.client.get(f'/api/v1/doctors/{self.doctor.id}/slots/?date={target_monday.isoformat()}')
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertEqual(len(res.data), 1)
        slots = res.data[0]['slots']
        self.assertEqual(len(slots), 12)
        self.assertEqual(slots[0]['serial'], 1)
        self.assertEqual(slots[0]['start_time'], '16:00:00')
        self.assertEqual(slots[-1]['serial'], 12)
        self.assertEqual(slots[-1]['start_time'], '21:30:00')
        self.assertEqual(slots[0]['status'], 'available')

    def test_list_endpoints_have_constant_queries_and_no_duplicates(self):
        for i in range(4):
            clinic = Clinic.objects.create(
                name=f'Clinic {i}',
                code=f'CL{i}',
                address=f'Address {i}',
                phone=f'0171100010{i}',
            )
            u = User.objects.create_user(
                email=f'doc{i}@sebasetu.com',
                password='Password123!',
                first_name=f'Doc{i}',
                last_name='Test',
            )
            d = Doctor.objects.create(
                user=u,
                clinic=clinic,
                specialty='General',
                qualification='MBBS',
                consultation_fee='500.00',
            )
            DoctorSchedule.objects.create(
                doctor=d,
                weekday=1,
                start_time=time(16, 0),
                end_time=time(20, 0),
                slot_minutes=20,
            )

        with CaptureQueriesContext(connection) as ctx:
            res = self.client.get('/api/v1/clinics/')
            self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertLessEqual(len(ctx), 2)
        self.assertNoDuplicateQueries(ctx)

        with CaptureQueriesContext(connection) as ctx:
            res = self.client.get('/api/v1/doctors/')
            self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertLessEqual(len(ctx), 3)
        self.assertNoDuplicateQueries(ctx)

        with CaptureQueriesContext(connection) as ctx:
            res = self.client.get('/api/v1/schedules/')
            self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertLessEqual(len(ctx), 2)
        self.assertNoDuplicateQueries(ctx)

        target_monday = next_weekday(0)
        with CaptureQueriesContext(connection) as ctx:
            res = self.client.get(f'/api/v1/doctors/{self.doctor.id}/slots/?date={target_monday.isoformat()}')
            self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertLessEqual(len(ctx), 4)
        self.assertNoDuplicateQueries(ctx)

    def test_update_schedule_rejects_overlap_with_409(self):
        morning = DoctorSchedule.objects.create(
            doctor=self.doctor,
            weekday=0,
            start_time=time(10, 0),
            end_time=time(13, 0),
            slot_minutes=30,
        )
        self.client.force_authenticate(user=self.admin)
        res = self.client.patch(f'/api/v1/schedules/{morning.id}/', {
            'start_time': '15:00:00',
            'end_time': '17:00:00',
        })
        self.assertEqual(res.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(res.data['code'], 'schedule_overlap')
