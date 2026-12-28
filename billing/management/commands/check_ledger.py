from django.core.management.base import BaseCommand, CommandError
from django.db.models import DecimalField, F, Q, Sum, Value
from django.db.models.functions import Coalesce

from billing.models import Invoice, Transaction


class Command(BaseCommand):
    help = 'Compare every invoice paid/refunded totals with the transaction ledger.'

    def handle(self, *args, **options):
        def sum_by_type(kind):
            return Coalesce(
                Sum('transactions__amount', filter=Q(transactions__type=kind)),
                Value(0),
                output_field=DecimalField(max_digits=12, decimal_places=2),
            )

        mismatched = list(
            Invoice.objects.annotate(
                ledger_paid=sum_by_type(Transaction.PAYMENT),
                ledger_refunded=sum_by_type(Transaction.REFUND),
            ).exclude(ledger_paid=F('paid'), ledger_refunded=F('refunded'))
        )
        for inv in mismatched:
            self.stderr.write(
                f'{inv}: invoice={inv.paid}/{inv.refunded}, ledger={inv.ledger_paid}/{inv.ledger_refunded}'
            )
        if mismatched:
            raise CommandError(f'{len(mismatched)} invoice(s) do not match the ledger.')
        self.stdout.write(self.style.SUCCESS(f'All {Invoice.objects.count()} invoices match the ledger.'))
