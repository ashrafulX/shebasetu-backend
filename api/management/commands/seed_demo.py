from datetime import date, time
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.db import transaction

from clinic.models import Branch, Clinic, Doctor, DoctorSchedule
from diagnostic.models import Test
from patient.models import Patient

User = get_user_model()


class Command(BaseCommand):
    help = 'Idempotently seed sample branches, doctors, schedules, tests, and demo accounts.'

    @transaction.atomic
    def handle(self, *args, **options):
        clinic, _ = Clinic.objects.get_or_create(
            code='SSHC',
            defaults={
                'name': 'SebaSetu Healthcare',
                'address': 'Dhaka, Bangladesh',
                'phone': '01700000100',
            },
        )
        dhanmondi, _ = Branch.objects.get_or_create(
            code='DHN',
            defaults={
                'clinic': clinic,
                'name': 'Dhanmondi',
                'address': 'Road 27, Dhanmondi, Dhaka',
                'phone': '01700000101',
            },
        )
        uttara, _ = Branch.objects.get_or_create(
            code='UTR',
            defaults={
                'clinic': clinic,
                'name': 'Uttara',
                'address': 'Sector 7, Uttara, Dhaka',
                'phone': '01700000102',
            },
        )

        demo_users = [
            ('super.demo@sebasetu.com', 'Super', 'Management', User.ADMIN, None, True, True),
            ('staff.dhn@sebasetu.com', 'Ayesha', 'Desk', User.STAFF, dhanmondi, False, False),
            ('finance.demo@sebasetu.com', 'Karim', 'Accountant', User.ACCOUNTANT, None, False, False),
            ('lab.dhn@sebasetu.com', 'Hasan', 'LabTech', User.LAB_TECH, dhanmondi, False, False),
            ('path.demo@sebasetu.com', 'Rafiq', 'Pathologist', User.PATHOLOGIST, None, False, False),
            ('dr.cardio@sebasetu.com', 'Farhana', 'Rahman', User.DOCTOR, dhanmondi, False, False),
            ('dr.medicine@sebasetu.com', 'Mahmud', 'Hasan', User.DOCTOR, uttara, False, False),
            ('patient.demo@sebasetu.com', 'Nabila', 'Islam', User.PATIENT, None, False, False),
        ]
        users = {}
        for email, first, last, role, branch, is_staff, is_super in demo_users:
            user, created = User.objects.get_or_create(
                email=email,
                defaults={
                    'first_name': first,
                    'last_name': last,
                    'role': role,
                    'branch': branch,
                    'is_staff': is_staff,
                    'is_superuser': is_super,
                },
            )
            if created:
                user.set_password('DemoPass123!')
                user.save(update_fields=['password'])
            users[email] = user

        doc1, _ = Doctor.objects.get_or_create(
            user=users['dr.cardio@sebasetu.com'],
            defaults={
                'clinic': clinic,
                'branch': dhanmondi,
                'specialty': 'Cardiology',
                'qualification': 'MBBS, MD (Cardiology)',
                'consultation_fee': Decimal('1000.00'),
            },
        )
        doc2, _ = Doctor.objects.get_or_create(
            user=users['dr.medicine@sebasetu.com'],
            defaults={
                'clinic': clinic,
                'branch': uttara,
                'specialty': 'Internal Medicine',
                'qualification': 'MBBS, FCPS',
                'consultation_fee': Decimal('800.00'),
            },
        )

        for doctor, room in ((doc1, '201'), (doc2, '301')):
            for weekday in (0, 2, 5):
                DoctorSchedule.objects.get_or_create(
                    doctor=doctor,
                    weekday=weekday,
                    start_time=time(16, 0),
                    end_time=time(22, 0),
                    defaults={'slot_minutes': 30, 'room': room},
                )

        demo_tests = [
            (
                'CBC', 'Complete Blood Count', 'Hematology', 'Blood', Decimal('500.00'), 6,
                [
                    {'name': 'Hemoglobin', 'unit': 'g/dL', 'low': 12, 'high': 16},
                    {'name': 'WBC', 'unit': '10^9/L', 'low': 4, 'high': 11},
                ],
            ),
            (
                'LIP', 'Lipid Profile', 'Biochemistry', 'Blood', Decimal('750.00'), 12,
                [
                    {'name': 'Total Cholesterol', 'unit': 'mg/dL', 'low': 0, 'high': 200},
                    {'name': 'Triglycerides', 'unit': 'mg/dL', 'low': 0, 'high': 150},
                ],
            ),
            (
                'FBS', 'Fasting Blood Sugar', 'Biochemistry', 'Blood', Decimal('300.00'), 4,
                [{'name': 'Glucose', 'unit': 'mmol/L', 'low': 3.9, 'high': 6.1}],
            ),
        ]
        for code, name, cat, sample, price, tat, params in demo_tests:
            Test.objects.get_or_create(
                code=code,
                defaults={
                    'name': name,
                    'category': cat,
                    'sample_type': sample,
                    'price': price,
                    'turnaround_hours': tat,
                    'parameters': params,
                },
            )

        Patient.objects.get_or_create(
            user=users['patient.demo@sebasetu.com'],
            defaults={
                'full_name': 'Nabila Islam',
                'phone': '01711000200',
                'date_of_birth': date(1995, 4, 15),
                'gender': 'F',
                'registered_branch': dhanmondi,
            },
        )

        self.stdout.write(self.style.SUCCESS('Demo data seeded cleanly.'))
