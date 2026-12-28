from decimal import Decimal

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Count, DecimalField, F, Q, Sum
from django.db.models.functions import Coalesce
from django.http import Http404

from api.exceptions import BusinessRuleError, ConflictError
from audit.services import AuditService
from billing.models import Invoice, InvoiceItem, Transaction
from users.models import User

ZERO = Decimal('0.00')
MONEY = DecimalField(max_digits=14, decimal_places=2)


def _money_sum(expr, condition=None):
    if condition is not None:
        return Coalesce(Sum(expr, filter=condition), ZERO, output_field=MONEY)
    return Coalesce(Sum(expr), ZERO, output_field=MONEY)


class BillingService:
    @staticmethod
    def bill_appointment(appointment):
        existing = Invoice.objects.filter(appointment=appointment).first()
        if existing:
            return existing
        fee = appointment.doctor.consultation_fee
        branch_id = appointment.branch_id or appointment.doctor.branch_id
        invoice = Invoice.objects.create(
            patient_id=appointment.patient_id,
            branch_id=branch_id,
            appointment=appointment,
            subtotal=fee,
            total=fee,
        )
        InvoiceItem.objects.create(
            invoice=invoice,
            description=f'Consultation — {appointment.doctor.name}',
            amount=fee,
        )
        return invoice

    @staticmethod
    def bill_test_order(order, items):
        subtotal = sum((item.price for item in items), ZERO)
        invoice = Invoice.objects.create(
            patient_id=order.patient_id,
            branch_id=order.branch_id,
            test_order=order,
            subtotal=subtotal,
            total=subtotal,
        )
        InvoiceItem.objects.bulk_create([
            InvoiceItem(
                invoice=invoice,
                description=item.test.name,
                amount=item.price,
                test_item=item,
            )
            for item in items
        ])
        return invoice

    @staticmethod
    def _lock_invoice(invoice_id, actor=None):
        qs = Invoice.objects.select_for_update(of=('self',)).select_related('patient', 'branch')
        if actor and not actor.is_superuser and actor.role != User.ADMIN and getattr(actor, 'branch_id', None):
            qs = qs.filter(branch_id=actor.branch_id)
        try:
            return qs.get(pk=invoice_id)
        except (Invoice.DoesNotExist, ValueError):
            raise Http404('Invoice not found.')

    @staticmethod
    @transaction.atomic
    def cancel_test_charge(actor, test_item, reason=''):
        line = InvoiceItem.objects.select_related('invoice').filter(test_item=test_item).first()
        if not line or line.is_cancelled:
            return None
        invoice = BillingService._lock_invoice(line.invoice_id)
        before = str(invoice.total)
        line.is_cancelled = True
        line.save(update_fields=['is_cancelled'])
        invoice.subtotal = max(invoice.subtotal - line.amount, ZERO)
        invoice.discount = min(invoice.discount, invoice.subtotal)
        invoice.total = invoice.subtotal - invoice.discount
        invoice.is_void = not invoice.items.filter(is_cancelled=False).exists()
        invoice.save(update_fields=['subtotal', 'discount', 'total', 'is_void'])
        AuditService.record(
            actor,
            'invoice.item_cancelled',
            invoice,
            changes={'total': [before, str(invoice.total)]},
            reason=reason,
            branch_id=invoice.branch_id,
        )
        return invoice

    @staticmethod
    @transaction.atomic
    def set_discount(actor, invoice_id, amount, reason):
        invoice = BillingService._lock_invoice(invoice_id, actor=actor)
        if invoice.is_void:
            raise BusinessRuleError('Cannot apply a discount to a void invoice.', code='invoice_void')
        if amount > invoice.subtotal:
            raise BusinessRuleError('Discount cannot exceed the invoice subtotal.', code='discount_too_large')
        if not actor.is_superuser and actor.role == User.STAFF:
            max_pct = getattr(settings, 'STAFF_MAX_DISCOUNT_PERCENT', 10)
            limit = (invoice.subtotal * Decimal(max_pct) / Decimal('100')).quantize(Decimal('0.01'))
            if amount > limit:
                raise BusinessRuleError(
                    f'Desk staff can apply up to {max_pct}% discount ({limit:.2f}). Ask finance for a higher discount.',
                    code='discount_limit',
                )
        before = str(invoice.discount)
        invoice.discount = amount
        invoice.discount_reason = reason[:200]
        invoice.total = invoice.subtotal - amount
        invoice.save(update_fields=['discount', 'discount_reason', 'total'])
        AuditService.record(
            actor,
            'invoice.discounted',
            invoice,
            changes={'discount': [before, str(amount)]},
            reason=reason,
            branch_id=invoice.branch_id,
        )
        return invoice

    @staticmethod
    def _replay(key, invoice, kind, amount):
        existing = Transaction.objects.filter(idempotency_key=key).first()
        if existing and (existing.invoice_id, existing.type, existing.amount) != (invoice.pk, kind, amount):
            raise ConflictError(
                'This Idempotency-Key was already used for a different transaction.',
                code='idempotency_mismatch',
            )
        return existing

    @staticmethod
    @transaction.atomic
    def _record_money(actor, invoice_id, kind, amount, method, key, reference='', reason=''):
        invoice = BillingService._lock_invoice(invoice_id, actor=actor)
        existing = BillingService._replay(key, invoice, kind, amount)
        if existing:
            return existing, invoice, False

        if kind == Transaction.PAYMENT:
            if invoice.is_void:
                raise BusinessRuleError('Cannot pay a void invoice.', code='invoice_void')
            if amount > invoice.due:
                raise ConflictError(
                    f'Only {invoice.due:.2f} is due on this invoice.',
                    code='overpayment',
                    due=f'{invoice.due:.2f}',
                )
            invoice.paid += amount
        else:
            if amount > invoice.net_paid:
                raise ConflictError(
                    f'Only {invoice.net_paid:.2f} can be refunded on this invoice.',
                    code='over_refund',
                )
            invoice.refunded += amount

        try:
            with transaction.atomic():
                entry = Transaction.objects.create(
                    invoice=invoice,
                    branch_id=invoice.branch_id,
                    type=kind,
                    amount=amount,
                    method=method,
                    reference=reference[:60],
                    reason=reason[:200],
                    idempotency_key=key,
                    created_by=actor,
                )
                invoice.save(update_fields=['paid', 'refunded'])
        except IntegrityError:
            existing = BillingService._replay(key, invoice, kind, amount)
            if existing:
                return existing, invoice, False
            raise ConflictError('Conflicting payment attempt. Please retry.', code='payment_conflict')

        AuditService.record(
            actor,
            f'invoice.{kind.lower()}',
            invoice,
            changes={'amount': str(amount), 'method': method},
            reason=reason or reference,
            branch_id=invoice.branch_id,
        )
        return entry, invoice, True

    @staticmethod
    def pay(actor, invoice_id, amount, method, key, reference=''):
        return BillingService._record_money(
            actor, invoice_id, Transaction.PAYMENT, amount, method, key, reference=reference,
        )

    @staticmethod
    def refund(actor, invoice_id, amount, method, key, reason):
        return BillingService._record_money(
            actor, invoice_id, Transaction.REFUND, amount, method, key, reason=reason,
        )

    @staticmethod
    def financial_report(start_date=None, end_date=None, branch_id=None):
        invoices = Invoice.objects.all()
        txs = Transaction.objects.all()
        if start_date:
            invoices = invoices.filter(created_at__date__gte=start_date)
            txs = txs.filter(created_at__date__gte=start_date)
        if end_date:
            invoices = invoices.filter(created_at__date__lte=end_date)
            txs = txs.filter(created_at__date__lte=end_date)
        if branch_id:
            invoices = invoices.filter(branch_id=branch_id)
            txs = txs.filter(branch_id=branch_id)

        net_paid_expr = F('paid') - F('refunded')
        due_expr = F('total') - net_paid_expr
        refund_due_expr = net_paid_expr - F('total')

        inv_agg = invoices.aggregate(
            invoice_count=Count('id'),
            billed_subtotal=_money_sum('subtotal'),
            total_discount=_money_sum('discount'),
            billed_total=_money_sum('total'),
            consultation_billed=_money_sum('total', Q(appointment__isnull=False)),
            diagnostic_billed=_money_sum('total', Q(test_order__isnull=False)),
            outstanding_due=_money_sum(due_expr, Q(total__gt=net_paid_expr)),
            refund_due=_money_sum(refund_due_expr, Q(total__lt=net_paid_expr)),
        )

        pay_q = Q(type=Transaction.PAYMENT)
        ref_q = Q(type=Transaction.REFUND)
        tx_agg = txs.aggregate(
            collected=_money_sum('amount', pay_q),
            refunded=_money_sum('amount', ref_q),
            cash_net=_money_sum('amount', pay_q & Q(method='CASH')) - _money_sum('amount', ref_q & Q(method='CASH')),
            card_net=_money_sum('amount', pay_q & Q(method='CARD')) - _money_sum('amount', ref_q & Q(method='CARD')),
            mobile_net=(
                _money_sum('amount', pay_q & Q(method='MOBILE'))
                - _money_sum('amount', ref_q & Q(method='MOBILE'))
            ),
        )

        branch_inv_rows = (
            invoices.order_by()
            .values('branch_id', 'branch__name')
            .annotate(
                invoice_count=Count('id'),
                billed_total=_money_sum('total'),
                total_discount=_money_sum('discount'),
                outstanding_due=_money_sum(due_expr, Q(total__gt=net_paid_expr)),
                refund_due=_money_sum(refund_due_expr, Q(total__lt=net_paid_expr)),
            )
        )
        branch_tx_rows = (
            txs.order_by()
            .values('branch_id', 'branch__name')
            .annotate(
                collected=_money_sum('amount', pay_q),
                refunded=_money_sum('amount', ref_q),
            )
        )

        branches = {}
        for row in branch_inv_rows:
            bid = row['branch_id']
            branches[bid] = {
                'branch_id': bid,
                'branch_name': row['branch__name'] or 'Unassigned',
                'invoice_count': row['invoice_count'],
                'billed_total': f"{row['billed_total']:.2f}",
                'total_discount': f"{row['total_discount']:.2f}",
                'collected': '0.00',
                'refunded': '0.00',
                'net_revenue': '0.00',
                'outstanding_due': f"{row['outstanding_due']:.2f}",
                'refund_due': f"{row['refund_due']:.2f}",
            }
        for row in branch_tx_rows:
            bid = row['branch_id']
            entry = branches.setdefault(bid, {
                'branch_id': bid,
                'branch_name': row['branch__name'] or 'Unassigned',
                'invoice_count': 0,
                'billed_total': '0.00',
                'total_discount': '0.00',
                'collected': '0.00',
                'refunded': '0.00',
                'net_revenue': '0.00',
                'outstanding_due': '0.00',
                'refund_due': '0.00',
            })
            net = row['collected'] - row['refunded']
            entry['collected'] = f"{row['collected']:.2f}"
            entry['refunded'] = f"{row['refunded']:.2f}"
            entry['net_revenue'] = f'{net:.2f}'

        net_revenue = tx_agg['collected'] - tx_agg['refunded']
        return {
            'totals': {
                'invoice_count': inv_agg['invoice_count'],
                'billed_subtotal': f"{inv_agg['billed_subtotal']:.2f}",
                'total_discount': f"{inv_agg['total_discount']:.2f}",
                'billed_total': f"{inv_agg['billed_total']:.2f}",
                'consultation_billed': f"{inv_agg['consultation_billed']:.2f}",
                'diagnostic_billed': f"{inv_agg['diagnostic_billed']:.2f}",
                'collected': f"{tx_agg['collected']:.2f}",
                'refunded': f"{tx_agg['refunded']:.2f}",
                'net_revenue': f'{net_revenue:.2f}',
                'outstanding_due': f"{inv_agg['outstanding_due']:.2f}",
                'refund_due': f"{inv_agg['refund_due']:.2f}",
            },
            'by_method': {
                'CASH': f"{tx_agg['cash_net']:.2f}",
                'CARD': f"{tx_agg['card_net']:.2f}",
                'MOBILE': f"{tx_agg['mobile_net']:.2f}",
            },
            'by_branch': sorted(branches.values(), key=lambda b: b['branch_name']),
        }
