from datetime import date, time
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from appointment.models import Appointment
from audit.models import AuditLog
from billing.models import Invoice, Transaction
from clinic.models import Branch, Clinic, Doctor, DoctorSchedule
from diagnostic.models import Test
from patient.models import Patient

User = get_user_model()


class BillingAndFinanceTests(APITestCase):
    def setUp(self):
        self.today = timezone.localdate()
        self.admin = User.objects.create_superuser(
            email='admin@sebasetu.com',
            password='Password123!',
            first_name='Admin',
            last_name='User',
        )
        self.accountant = User.objects.create_user(
            email='finance@sebasetu.com',
            password='Password123!',
            first_name='Rashed',
            last_name='Finance',
            role=User.ACCOUNTANT,
        )
        self.staff = User.objects.create_user(
            email='staff@sebasetu.com',
            password='Password123!',
            first_name='Desk',
            last_name='Staff',
            role=User.STAFF,
        )
        self.doc_user = User.objects.create_user(
            email='dr.fee@sebasetu.com',
            password='Password123!',
            first_name='Kamrul',
            last_name='Islam',
            role=User.DOCTOR,
        )
        self.patient_user = User.objects.create_user(
            email='patient@sebasetu.com',
            password='Password123!',
            first_name='Tanvir',
            last_name='Hasan',
            role=User.PATIENT,
        )

        self.clinic = Clinic.objects.create(
            name='SebaSetu Health',
            code='SSH',
            address='Dhaka',
            phone='01700000001',
        )
        self.dhanmondi = Branch.objects.create(
            clinic=self.clinic,
            name='Dhanmondi',
            code='DHN',
            address='Road 27, Dhanmondi',
            phone='01700000011',
        )
        self.uttara = Branch.objects.create(
            clinic=self.clinic,
            name='Uttara',
            code='UTR',
            address='Sector 7, Uttara',
            phone='01700000022',
        )
        self.doctor = Doctor.objects.create(
            user=self.doc_user,
            clinic=self.clinic,
            branch=self.dhanmondi,
            specialty='Cardiology',
            qualification='MBBS, MD',
            consultation_fee=Decimal('1000.00'),
        )
        self.schedule = DoctorSchedule.objects.create(
            doctor=self.doctor,
            weekday=self.today.weekday(),
            start_time=time(0, 0),
            end_time=time(23, 30),
            slot_minutes=30,
            room='101',
        )
        self.patient = Patient.objects.create(
            user=self.patient_user,
            full_name='Tanvir Hasan',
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
            parameters=[{'name': 'Hemoglobin', 'unit': 'g/dL', 'low': 13, 'high': 17}],
        )
        self.lipid = Test.objects.create(
            code='LIP',
            name='Lipid Profile',
            category='Biochemistry',
            sample_type='Blood',
            price=Decimal('700.00'),
            parameters=[{'name': 'Cholesterol', 'unit': 'mg/dL', 'low': 0, 'high': 200}],
        )

    def assertNoDuplicateQueries(self, queries):
        sql_list = [q['sql'] for q in queries]
        duplicates = [sql for sql in set(sql_list) if sql_list.count(sql) > 1]
        self.assertEqual(duplicates, [], f'Duplicate SQL queries detected: {duplicates}')

    def test_no_fee_at_booking_auto_billed_only_when_doctor_completes_consultation(self):
        # 1. Patient books appointment -> NO invoice yet!
        self.client.force_authenticate(user=self.patient_user)
        book_res = self.client.post('/api/v1/appointments/', {
            'schedule': self.schedule.id,
            'date': self.today.isoformat(),
            'start_time': '23:00:00',
            'reason': 'Chest checkup',
        }, format='json')
        self.assertEqual(book_res.status_code, status.HTTP_201_CREATED)
        appt_id = book_res.data['id']
        self.assertEqual(Invoice.objects.count(), 0)

        # 2. Staff checks in -> still NO invoice
        self.client.force_authenticate(user=self.staff)
        self.client.post(f'/api/v1/appointments/{appt_id}/check_in/')
        self.assertEqual(Invoice.objects.count(), 0)

        # 3. Doctor calls next -> still NO invoice until consultation completes
        self.client.force_authenticate(user=self.doc_user)
        self.client.post(f'/api/v1/queues/{self.schedule.id}/call_next/')
        self.assertEqual(Invoice.objects.count(), 0)

        # 4. Doctor completes consultation -> consultation fee (1000.00) auto-billed at Dhanmondi branch!
        comp = self.client.post(f'/api/v1/appointments/{appt_id}/complete/')
        self.assertEqual(comp.status_code, status.HTTP_200_OK)
        self.assertEqual(Invoice.objects.count(), 1)
        inv = Invoice.objects.select_related('branch').first()
        self.assertEqual(inv.total, Decimal('1000.00'))
        self.assertEqual(inv.branch_id, self.dhanmondi.id)
        self.assertEqual(inv.status, 'UNPAID')

        # 5. Customer/Patient cannot access billing/finance endpoints (403)
        self.client.force_authenticate(user=self.patient_user)
        self.assertEqual(self.client.get('/api/v1/invoices/').status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(self.client.get('/api/v1/transactions/').status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(self.client.get('/api/v1/invoices/report/').status_code, status.HTTP_403_FORBIDDEN)

    def test_partial_payments_idempotency_discounts_refunds_and_ledger_integrity(self):
        # Create diagnostic order at Uttara branch -> auto-creates 1200.00 invoice at Uttara
        self.client.force_authenticate(user=self.staff)
        order = self.client.post('/api/v1/test-orders/', {
            'patient': self.patient.id,
            'branch': self.uttara.id,
            'test_ids': [self.cbc.id, self.lipid.id],
        }, format='json')
        self.assertEqual(order.status_code, status.HTTP_201_CREATED)
        inv = Invoice.objects.get(test_order_id=order.data['id'])
        self.assertEqual(inv.total, Decimal('1200.00'))
        self.assertEqual(inv.branch_id, self.uttara.id)

        # Missing Idempotency-Key rejected
        no_key = self.client.post(f'/api/v1/invoices/{inv.id}/pay/', {
            'amount': '400.00',
            'method': 'CASH',
        }, format='json')
        self.assertEqual(no_key.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(no_key.data['code'], 'idempotency_key_required')

        # Partial payment #1 (400.00 CASH) -> PARTIAL, due=800.00 (no duplicate queries)
        with CaptureQueriesContext(connection) as pay_ctx:
            pay1 = self.client.post(
                f'/api/v1/invoices/{inv.id}/pay/',
                {'amount': '400.00', 'method': 'CASH'},
                format='json',
                HTTP_IDEMPOTENCY_KEY='pay-key-0001',
            )
            self.assertEqual(pay1.status_code, status.HTTP_201_CREATED)
        self.assertNoDuplicateQueries(pay_ctx)
        self.assertEqual(pay1.data['status'], 'PARTIAL')
        self.assertEqual(Decimal(pay1.data['due']), Decimal('800.00'))

        # Repeating same Idempotency-Key returns 200 OK without double-charging!
        replay = self.client.post(
            f'/api/v1/invoices/{inv.id}/pay/',
            {'amount': '400.00', 'method': 'CASH'},
            format='json',
            HTTP_IDEMPOTENCY_KEY='pay-key-0001',
        )
        self.assertEqual(replay.status_code, status.HTTP_200_OK)
        self.assertEqual(Transaction.objects.count(), 1)

        # Reusing key with different amount -> 409 idempotency_mismatch
        mismatch = self.client.post(
            f'/api/v1/invoices/{inv.id}/pay/',
            {'amount': '500.00', 'method': 'CASH'},
            format='json',
            HTTP_IDEMPOTENCY_KEY='pay-key-0001',
        )
        self.assertEqual(mismatch.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(mismatch.data['code'], 'idempotency_mismatch')

        # Staff discount > 10% (120.00) rejected with 400 discount_limit
        big_disc = self.client.post(f'/api/v1/invoices/{inv.id}/discount/', {
            'amount': '300.00',
            'reason': 'VIP',
        }, format='json')
        self.assertEqual(big_disc.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(big_disc.data['code'], 'discount_limit')

        # Staff discount <= 10% (100.00) allowed -> total becomes 1100.00, due=700.00
        ok_disc = self.client.post(f'/api/v1/invoices/{inv.id}/discount/', {
            'amount': '100.00',
            'reason': 'Senior citizen',
        }, format='json')
        self.assertEqual(ok_disc.status_code, status.HTTP_200_OK)
        self.assertEqual(Decimal(ok_disc.data['total']), Decimal('1100.00'))
        self.assertEqual(Decimal(ok_disc.data['due']), Decimal('700.00'))

        # Overpayment (> 700.00) rejected with 409
        overpay = self.client.post(
            f'/api/v1/invoices/{inv.id}/pay/',
            {'amount': '800.00', 'method': 'CARD'},
            format='json',
            HTTP_IDEMPOTENCY_KEY='pay-key-over',
        )
        self.assertEqual(overpay.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(overpay.data['code'], 'overpayment')

        # Pay remaining 700.00 -> PAID
        pay2 = self.client.post(
            f'/api/v1/invoices/{inv.id}/pay/',
            {'amount': '700.00', 'method': 'MOBILE', 'reference': 'BKASH-123'},
            format='json',
            HTTP_IDEMPOTENCY_KEY='pay-key-0002',
        )
        self.assertEqual(pay2.status_code, status.HTTP_201_CREATED)
        self.assertEqual(pay2.data['status'], 'PAID')

        # Cancel one test item (700.00 Lipid) -> total drops to 400.00, refundable=700.00, status=REFUND_DUE
        lipid_item = next(i for i in order.data['items'] if i['test'] == self.lipid.id)
        cancel_res = self.client.post(f"/api/v1/test-items/{lipid_item['id']}/cancel/", {
            'reason': 'Patient opted out',
        }, format='json')
        self.assertEqual(cancel_res.status_code, status.HTTP_200_OK)

        inv.refresh_from_db()
        self.assertEqual(inv.total, Decimal('400.00'))
        self.assertEqual(inv.refundable, Decimal('700.00'))
        self.assertEqual(inv.status, 'REFUND_DUE')

        # Desk staff cannot refund (403); Accountant refunds 700.00 -> PAID
        self.assertEqual(
            self.client.post(
                f'/api/v1/invoices/{inv.id}/refund/',
                {'amount': '700.00', 'method': 'CASH', 'reason': 'Cancelled test'},
                format='json',
                HTTP_IDEMPOTENCY_KEY='ref-key-0001',
            ).status_code,
            status.HTTP_403_FORBIDDEN,
        )

        self.client.force_authenticate(user=self.accountant)
        ref = self.client.post(
            f'/api/v1/invoices/{inv.id}/refund/',
            {'amount': '700.00', 'method': 'CASH', 'reason': 'Cancelled test'},
            format='json',
            HTTP_IDEMPOTENCY_KEY='ref-key-0001',
        )
        self.assertEqual(ref.status_code, status.HTTP_201_CREATED)
        self.assertEqual(ref.data['status'], 'PAID')
        self.assertEqual(Decimal(ref.data['net_paid']), Decimal('400.00'))

        # Transaction ledger is append-only
        tx = Transaction.objects.first()
        with self.assertRaises(ValueError):
            tx.amount = Decimal('1.00')
            tx.save()
        with self.assertRaises(ValueError):
            tx.delete()

        # Ledger reconciliation command passes & AuditLog tracked payment/discount/refund
        call_command('check_ledger')
        actions = set(AuditLog.objects.values_list('action', flat=True))
        self.assertTrue({'invoice.payment', 'invoice.discounted', 'invoice.refund'}.issubset(actions))

    def test_branch_wise_financial_report_csv_export_and_query_optimization(self):
        # 1. Consultation at Dhanmondi (1000.00, paid 600.00 -> 400.00 outstanding)
        appt = Appointment.objects.create(
            patient=self.patient,
            doctor=self.doctor,
            clinic=self.clinic,
            branch=self.dhanmondi,
            schedule=self.schedule,
            date=self.today,
            start_time=time(22, 0),
            serial=1,
            status=Appointment.IN_CONSULTATION,
            booked_by=self.patient_user,
        )
        self.client.force_authenticate(user=self.doc_user)
        self.client.post(f'/api/v1/appointments/{appt.id}/complete/')
        consult_inv = Invoice.objects.get(appointment=appt)

        self.client.force_authenticate(user=self.staff)
        self.client.post(
            f'/api/v1/invoices/{consult_inv.id}/pay/',
            {'amount': '600.00', 'method': 'CASH'},
            format='json',
            HTTP_IDEMPOTENCY_KEY='rep-pay-1',
        )

        # 2. Diagnostic order at Uttara (500.00, paid 500.00 CARD)
        order = self.client.post('/api/v1/test-orders/', {
            'patient': self.patient.id,
            'branch': self.uttara.id,
            'test_ids': [self.cbc.id],
        }, format='json')
        diag_inv = Invoice.objects.get(test_order_id=order.data['id'])
        self.client.post(
            f'/api/v1/invoices/{diag_inv.id}/pay/',
            {'amount': '500.00', 'method': 'CARD'},
            format='json',
            HTTP_IDEMPOTENCY_KEY='rep-pay-2',
        )

        # 3. Accountant pulls branch-wise financial report -> constant queries, zero duplicates
        self.client.force_authenticate(user=self.accountant)
        with CaptureQueriesContext(connection) as ctx:
            report_res = self.client.get('/api/v1/invoices/report/')
            self.assertEqual(report_res.status_code, status.HTTP_200_OK)
        self.assertLessEqual(len(ctx), 5)
        self.assertNoDuplicateQueries(ctx)

        totals = report_res.data['totals']
        self.assertEqual(Decimal(totals['billed_total']), Decimal('1500.00'))
        self.assertEqual(Decimal(totals['collected']), Decimal('1100.00'))
        self.assertEqual(Decimal(totals['outstanding_due']), Decimal('400.00'))

        by_branch = {row['branch_name']: row for row in report_res.data['by_branch']}
        self.assertEqual(Decimal(by_branch['Dhanmondi']['collected']), Decimal('600.00'))
        self.assertEqual(Decimal(by_branch['Dhanmondi']['outstanding_due']), Decimal('400.00'))
        self.assertEqual(Decimal(by_branch['Uttara']['collected']), Decimal('500.00'))
        self.assertEqual(Decimal(by_branch['Uttara']['outstanding_due']), Decimal('0.00'))

        # List invoices & transactions optimized with zero duplicate queries
        with CaptureQueriesContext(connection) as ctx:
            inv_list = self.client.get('/api/v1/invoices/')
            self.assertEqual(inv_list.status_code, status.HTTP_200_OK)
        self.assertLessEqual(len(ctx), 4)
        self.assertNoDuplicateQueries(ctx)

        with CaptureQueriesContext(connection) as ctx:
            tx_list = self.client.get('/api/v1/transactions/')
            self.assertEqual(tx_list.status_code, status.HTTP_200_OK)
        self.assertLessEqual(len(ctx), 2)
        self.assertNoDuplicateQueries(ctx)

        # CSV export works cleanly
        csv_res = self.client.get('/api/v1/transactions/export/')
        self.assertEqual(csv_res.status_code, status.HTTP_200_OK)
        self.assertIn('text/csv', csv_res['Content-Type'])
        content = csv_res.content.decode('utf-8')
        self.assertIn('Dhanmondi', content)
        self.assertIn('Uttara', content)
