from datetime import date, timedelta

from django.contrib.auth import get_user_model
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from patient.models import Patient

User = get_user_model()


class PatientAPITests(APITestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(
            email='admin@sebasetu.com',
            password='Password123!',
            first_name='Admin',
            last_name='User',
        )
        self.user1 = User.objects.create_user(
            email='p1@sebasetu.com',
            password='Password123!',
            first_name='Rahim',
            last_name='Uddin',
        )
        self.user2 = User.objects.create_user(
            email='p2@sebasetu.com',
            password='Password123!',
            first_name='Salma',
            last_name='Begum',
        )

    def assertNoDuplicateQueries(self, queries):
        sql_list = [q['sql'] for q in queries]
        duplicates = [sql for sql in set(sql_list) if sql_list.count(sql) > 1]
        self.assertEqual(duplicates, [], f'Duplicate SQL queries detected: {duplicates}')

    def test_unauthenticated_user_cannot_access_patients(self):
        res = self.client.get('/api/patients/')
        self.assertEqual(res.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_user_can_create_own_patient_profile(self):
        self.client.force_authenticate(user=self.user1)
        res = self.client.post('/api/patients/', {
            'full_name': 'Rahim Uddin',
            'phone': '01711111111',
            'date_of_birth': '1995-05-10',
            'gender': 'M',
            'blood_group': 'O+',
            'address': 'Dhanmondi, Dhaka',
        })
        self.assertEqual(res.status_code, status.HTTP_201_CREATED)
        self.assertTrue(res.data['mrn'].startswith('SS-'))
        self.assertEqual(res.data['full_name'], 'Rahim Uddin')

    def test_user_cannot_create_second_patient_profile(self):
        Patient.objects.create(
            user=self.user1,
            full_name='Rahim Uddin',
            phone='01711111111',
            date_of_birth=date(1995, 5, 10),
            gender='M',
        )
        self.client.force_authenticate(user=self.user1)
        res = self.client.post('/api/patients/', {
            'full_name': 'Another Name',
            'phone': '01722222222',
            'date_of_birth': '1996-01-01',
            'gender': 'M',
        })
        self.assertEqual(res.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(res.data['code'], 'patient_exists')

    def test_duplicate_identity_returns_409(self):
        Patient.objects.create(
            full_name='Salma Begum',
            phone='01733333333',
            date_of_birth=date(1992, 8, 15),
            gender='F',
        )
        self.client.force_authenticate(user=self.admin)
        res = self.client.post('/api/patients/', {
            'full_name': 'salma begum',
            'phone': '01733333333',
            'date_of_birth': '1992-08-15',
            'gender': 'F',
        })
        self.assertEqual(res.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(res.data['code'], 'duplicate_patient')

    def test_patient_is_warned_when_the_front_desk_may_already_have_their_record(self):
        old = Patient.objects.create(
            full_name='Salma Begam', phone='01733333333', date_of_birth=date(1992, 3, 4), gender='F',
        )
        body = {'full_name': 'Salma Begum', 'phone': '+8801733333333', 'date_of_birth': '1992-03-04', 'gender': 'F'}
        self.client.force_authenticate(user=self.user2)
        warned = self.client.post('/api/patients/', body)
        self.assertEqual(warned.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(warned.data['code'], 'possible_duplicate')
        self.assertNotIn(old.full_name, str(warned.data))

        # A twin on the same phone is another person
        twin = self.client.post('/api/patients/', {**body, 'confirm_new': True})
        self.assertEqual(twin.status_code, status.HTTP_201_CREATED)

        # A record that has its own account needs no code, so there is nothing to warn about
        old.user = self.admin
        old.save()
        self.client.force_authenticate(user=self.user1)
        res = self.client.post('/api/patients/', {**body, 'full_name': 'Selim Uddin'})
        self.assertEqual(res.status_code, status.HTTP_201_CREATED)

    def test_future_date_of_birth_rejected(self):
        self.client.force_authenticate(user=self.user1)
        future = (timezone.localdate() + timedelta(days=5)).isoformat()
        res = self.client.post('/api/patients/', {
            'full_name': 'Future Patient',
            'phone': '01744444444',
            'date_of_birth': future,
            'gender': 'M',
        })
        self.assertEqual(res.status_code, status.HTTP_400_BAD_REQUEST)

    def test_patient_only_sees_own_record_while_staff_sees_all(self):
        p1 = Patient.objects.create(
            user=self.user1,
            full_name='Rahim Uddin',
            phone='01711111111',
            date_of_birth=date(1995, 5, 10),
            gender='M',
        )
        p2 = Patient.objects.create(
            user=self.user2,
            full_name='Salma Begum',
            phone='01722222222',
            date_of_birth=date(1993, 3, 20),
            gender='F',
        )

        self.client.force_authenticate(user=self.user1)
        res_p1 = self.client.get('/api/patients/')
        self.assertEqual(res_p1.status_code, status.HTTP_200_OK)
        self.assertEqual([item['id'] for item in res_p1.data['results']], [p1.id])

        res_other = self.client.get(f'/api/patients/{p2.id}/')
        self.assertEqual(res_other.status_code, status.HTTP_404_NOT_FOUND)

        self.client.force_authenticate(user=self.admin)
        res_admin = self.client.get('/api/patients/')
        self.assertEqual(res_admin.status_code, status.HTTP_200_OK)
        self.assertEqual(len(res_admin.data['results']), 2)

    def test_patient_list_has_constant_queries_and_no_duplicates(self):
        for i in range(5):
            u = User.objects.create_user(
                email=f'pat{i}@sebasetu.com',
                password='Password123!',
            )
            Patient.objects.create(
                user=u,
                full_name=f'Patient {i}',
                phone=f'0175555000{i}',
                date_of_birth=date(1990, 1, i + 1),
                gender='M',
            )

        self.client.force_authenticate(user=self.admin)
        with CaptureQueriesContext(connection) as ctx:
            res = self.client.get('/api/patients/')
            self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertLessEqual(len(ctx), 2)
        self.assertNoDuplicateQueries(ctx)
