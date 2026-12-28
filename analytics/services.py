from datetime import timedelta
from decimal import Decimal

from django.db.models import Avg, Count, DecimalField, DurationField, ExpressionWrapper, F, Q, Sum
from django.db.models.functions import Coalesce, TruncDate
from django.utils import timezone

from appointment.models import Appointment
from billing.models import Invoice, Transaction
from clinic.models import Branch, Doctor, DoctorLeave, DoctorSchedule
from clinic.services import SlotService
from diagnostic.models import Report, TestOrder, TestOrderItem
from patient.models import Patient

ZERO = Decimal('0.00')
MONEY = DecimalField(max_digits=14, decimal_places=2)


def _money_sum(expr, condition=None):
    if condition is not None:
        return Coalesce(Sum(expr, filter=condition), ZERO, output_field=MONEY)
    return Coalesce(Sum(expr), ZERO, output_field=MONEY)


def _format_money(value):
    return f'{(value or ZERO):.2f}'


def _to_minutes(duration):
    return round(duration.total_seconds() / 60) if duration else None


def _to_hours(duration):
    return round(duration.total_seconds() / 3600, 1) if duration else None


class AnalyticsService:
    @staticmethod
    def _period_meta(start, end, branch_id):
        return {
            'start': start.isoformat(),
            'end': end.isoformat(),
            'branch_id': branch_id,
        }

    @staticmethod
    def _appointments_qs(start, end, branch_id=None):
        qs = Appointment.objects.filter(date__range=(start, end))
        if branch_id:
            qs = qs.filter(branch_id=branch_id)
        return qs

    @staticmethod
    def _orders_qs(start, end, branch_id=None):
        qs = TestOrder.objects.filter(created_at__date__range=(start, end))
        if branch_id:
            qs = qs.filter(branch_id=branch_id)
        return qs

    @staticmethod
    def _transactions_qs(start, end, branch_id=None):
        qs = Transaction.objects.filter(created_at__date__range=(start, end))
        if branch_id:
            qs = qs.filter(branch_id=branch_id)
        return qs

    @staticmethod
    def _operations_section(start, end, branch_id=None):
        appointments = AnalyticsService._appointments_qs(start, end, branch_id)
        wait_expr = ExpressionWrapper(F('called_at') - F('checked_in_at'), output_field=DurationField())
        agg = appointments.aggregate(
            total_appointments=Count('id'),
            booked=Count('id', filter=Q(status=Appointment.BOOKED)),
            checked_in=Count('id', filter=Q(status=Appointment.CHECKED_IN)),
            in_consultation=Count('id', filter=Q(status=Appointment.IN_CONSULTATION)),
            completed=Count('id', filter=Q(status=Appointment.COMPLETED)),
            no_show=Count('id', filter=Q(status=Appointment.NO_SHOW)),
            cancelled=Count('id', filter=Q(status=Appointment.CANCELLED)),
            needs_reschedule=Count('id', filter=Q(status=Appointment.NEEDS_RESCHEDULE)),
            avg_wait=Avg(wait_expr, filter=Q(called_at__isnull=False, checked_in_at__isnull=False)),
        )

        daily_appts = {
            row['date']: row
            for row in appointments.order_by().values('date').annotate(
                total=Count('id'),
                completed=Count('id', filter=Q(status=Appointment.COMPLETED)),
                no_show=Count('id', filter=Q(status=Appointment.NO_SHOW)),
                cancelled=Count('id', filter=Q(status=Appointment.CANCELLED)),
            )
        }

        items_qs = TestOrderItem.objects.filter(order__created_at__date__range=(start, end))
        if branch_id:
            items_qs = items_qs.filter(order__branch_id=branch_id)
        daily_tests = dict(
            items_qs.exclude(status=TestOrderItem.CANCELLED)
            .order_by()
            .annotate(day=TruncDate('order__created_at'))
            .values_list('day')
            .annotate(total=Count('id'))
        )

        tx_qs = AnalyticsService._transactions_qs(start, end, branch_id)
        daily_cash = {}
        for row in tx_qs.order_by().annotate(day=TruncDate('created_at')).values('day', 'type').annotate(
            total=Sum('amount'),
        ):
            bucket = daily_cash.setdefault(row['day'], {'collected': ZERO, 'refunded': ZERO})
            if row['type'] == Transaction.PAYMENT:
                bucket['collected'] += row['total']
            else:
                bucket['refunded'] += row['total']

        daily = []
        for offset in range((end - start).days + 1):
            day = start + timedelta(days=offset)
            ap = daily_appts.get(day, {})
            cash = daily_cash.get(day, {'collected': ZERO, 'refunded': ZERO})
            net = cash['collected'] - cash['refunded']
            daily.append({
                'date': day.isoformat(),
                'total_appointments': ap.get('total', 0),
                'visits_completed': ap.get('completed', 0),
                'no_show': ap.get('no_show', 0),
                'cancelled': ap.get('cancelled', 0),
                'tests_ordered': daily_tests.get(day, 0),
                'collected': _format_money(cash['collected']),
                'refunded': _format_money(cash['refunded']),
                'net_revenue': _format_money(net),
            })

        return {
            'total_appointments': agg['total_appointments'],
            'booked': agg['booked'],
            'checked_in': agg['checked_in'],
            'in_consultation': agg['in_consultation'],
            'completed': agg['completed'],
            'no_show': agg['no_show'],
            'cancelled': agg['cancelled'],
            'needs_reschedule': agg['needs_reschedule'],
            'average_wait_minutes': _to_minutes(agg['avg_wait']),
            'daily': daily,
        }

    @staticmethod
    def _patient_branch_rows(start, end, branch_id=None):
        qs = Patient.objects.all()
        if branch_id:
            qs = qs.filter(registered_branch_id=branch_id)
        return list(
            qs.order_by()
            .values('registered_branch_id', 'registered_branch__name')
            .annotate(
                total_registered=Count('id'),
                new_registrations=Count('id', filter=Q(created_at__date__range=(start, end))),
            )
        )

    @staticmethod
    def _patients_section(start, end, branch_id=None, patient_rows=None, total_visits=None, total_orders=None):
        if patient_rows is None:
            patient_rows = AnalyticsService._patient_branch_rows(start, end, branch_id)

        appointments = AnalyticsService._appointments_qs(start, end, branch_id)
        orders = AnalyticsService._orders_qs(start, end, branch_id)

        activity = Patient.objects.filter(
            Q(pk__in=appointments.values('patient_id')) | Q(pk__in=orders.values('patient_id'))
        ).aggregate(
            active_patients=Count('id'),
            returning_patients=Count('id', filter=Q(created_at__date__lt=start)),
        )

        if total_visits is None:
            total_visits = appointments.count()
        if total_orders is None:
            total_orders = orders.count()

        return {
            'total_registered': sum(r['total_registered'] for r in patient_rows),
            'new_registrations': sum(r['new_registrations'] for r in patient_rows),
            'active_patients': activity['active_patients'],
            'returning_patients': activity['returning_patients'],
            'total_visits': total_visits,
            'total_test_orders': total_orders,
        }

    @staticmethod
    def _doctors_section(start, end, branch_id=None, doctors_list=None):
        today = timezone.localdate()
        if doctors_list is None:
            doctors_qs = Doctor.objects.filter(is_active=True).select_related('user', 'branch', 'clinic')
            if branch_id:
                doctors_qs = doctors_qs.filter(branch_id=branch_id)
            doctors_list = list(doctors_qs)

        schedules_qs = DoctorSchedule.objects.filter(is_active=True, doctor__is_active=True)
        leaves_qs = DoctorLeave.objects.filter(is_active=True, doctor__is_active=True).filter(
            Q(start_date__lte=end, end_date__gte=start) | Q(start_date__lte=today, end_date__gte=today)
        )
        inv_qs = Invoice.objects.filter(appointment__isnull=False, created_at__date__range=(start, end))
        if branch_id:
            schedules_qs = schedules_qs.filter(doctor__branch_id=branch_id)
            leaves_qs = leaves_qs.filter(doctor__branch_id=branch_id)
            inv_qs = inv_qs.filter(branch_id=branch_id)

        appointments = AnalyticsService._appointments_qs(start, end, branch_id)
        held_map = {
            row['doctor_id']: row
            for row in appointments.order_by().values('doctor_id').annotate(
                booked=Count('id', filter=Q(status__in=Appointment.HOLDS_SLOT)),
                completed=Count('id', filter=Q(status=Appointment.COMPLETED)),
                missed=Count('id', filter=Q(status=Appointment.NO_SHOW)),
            )
        }
        billed_map = dict(
            inv_qs.order_by().values_list('appointment__doctor_id').annotate(billed=_money_sum('total'))
        )

        # Group schedules & precomputed slot times by doctor and weekday
        slots_by_doc_day = {}
        for sched in schedules_qs:
            times = [slot_time for _, slot_time in SlotService.grid(sched)]
            slots_by_doc_day.setdefault(sched.doctor_id, {}).setdefault(sched.weekday, []).extend(times)

        leaves_by_doc = {}
        for leave in leaves_qs:
            leaves_by_doc.setdefault(leave.doctor_id, []).append(leave)

        # Weekday counts in [start, end]
        weekday_counts = {}
        for offset in range((end - start).days + 1):
            wd = (start + timedelta(days=offset)).weekday()
            weekday_counts[wd] = weekday_counts.get(wd, 0) + 1

        items = []
        on_leave_today_count = 0
        leaves_in_period_total = 0
        emergency_leaves_total = 0

        for doctor in doctors_list:
            doc_slots = slots_by_doc_day.get(doctor.pk, {})
            scheduled_slots = sum(
                len(times) * weekday_counts.get(wd, 0)
                for wd, times in doc_slots.items()
            )

            doc_leaves = leaves_by_doc.get(doctor.pk, [])
            period_leaves = [lv for lv in doc_leaves if lv.start_date <= end and lv.end_date >= start]
            on_leave_today = any(lv.start_date <= today <= lv.end_date for lv in doc_leaves)
            if on_leave_today:
                on_leave_today_count += 1

            leave_slots = 0
            if period_leaves and doc_slots:
                touched_dates = set()
                for lv in period_leaves:
                    lo = max(lv.start_date, start)
                    hi = min(lv.end_date, end)
                    for step in range((hi - lo).days + 1):
                        touched_dates.add(lo + timedelta(days=step))
                for day in touched_dates:
                    for slot_time in doc_slots.get(day.weekday(), ()):
                        if any(lv.covers(day, slot_time) for lv in period_leaves):
                            leave_slots += 1

            emergency_count = sum(1 for lv in period_leaves if lv.is_emergency)
            leaves_in_period_total += len(period_leaves)
            emergency_leaves_total += emergency_count

            effective_capacity = max(scheduled_slots - leave_slots, 0)
            stats = held_map.get(doctor.pk, {})
            booked = stats.get('booked', 0)
            completed = stats.get('completed', 0)
            missed = stats.get('missed', 0)
            available_slots = max(effective_capacity - booked, 0)
            utilisation = round(100.0 * booked / effective_capacity, 1) if effective_capacity else 0.0

            items.append({
                'id': doctor.pk,
                'name': doctor.name,
                'specialty': doctor.specialty,
                'branch_id': doctor.branch_id,
                'branch_name': doctor.branch.name if doctor.branch else None,
                'on_leave_today': on_leave_today,
                'leaves_in_period': len(period_leaves),
                'emergency_leaves': emergency_count,
                'scheduled_slots': scheduled_slots,
                'leave_slots': leave_slots,
                'effective_capacity': effective_capacity,
                'booked': booked,
                'completed': completed,
                'missed': missed,
                'available_slots': available_slots,
                'utilisation_percent': utilisation,
                'consultation_billed': _format_money(billed_map.get(doctor.pk, ZERO)),
            })

        items.sort(key=lambda r: (-r['utilisation_percent'], r['name']))
        total_active = len(doctors_list)
        return {
            'summary': {
                'total_active': total_active,
                'available_today': total_active - on_leave_today_count,
                'on_leave_today': on_leave_today_count,
                'leaves_in_period': leaves_in_period_total,
                'emergency_leaves_in_period': emergency_leaves_total,
            },
            'items': items,
        }

    @staticmethod
    def _diagnostic_branch_rows(start, end, branch_id=None):
        now = timezone.now()
        items_qs = TestOrderItem.objects.all()
        if branch_id:
            items_qs = items_qs.filter(order__branch_id=branch_id)
        period_q = Q(order__created_at__date__range=(start, end))
        return list(
            items_qs.order_by()
            .values('order__branch_id')
            .annotate(
                orders_count=Count('order_id', filter=period_q, distinct=True),
                items_ordered=Count('id', filter=period_q),
                items_cancelled=Count('id', filter=period_q & Q(status=TestOrderItem.CANCELLED)),
                ordered_pending=Count('id', filter=Q(status=TestOrderItem.ORDERED)),
                collected_pending=Count('id', filter=Q(status=TestOrderItem.COLLECTED)),
                in_progress_pending=Count('id', filter=Q(status=TestOrderItem.IN_PROGRESS)),
                in_review_pending=Count('id', filter=Q(status=TestOrderItem.IN_REVIEW)),
                overdue=Count('id', filter=Q(status__in=TestOrderItem.OVERDUE_STATUSES, due_at__lt=now)),
            )
        )

    @staticmethod
    def _diagnostics_section(start, end, branch_id=None, diag_branch_rows=None):
        if diag_branch_rows is None:
            diag_branch_rows = AnalyticsService._diagnostic_branch_rows(start, end, branch_id)

        reports_qs = Report.objects.all()
        items_period_qs = TestOrderItem.objects.filter(order__created_at__date__range=(start, end))
        if branch_id:
            reports_qs = reports_qs.filter(item__order__branch_id=branch_id)
            items_period_qs = items_period_qs.filter(order__branch_id=branch_id)

        turnaround_expr = ExpressionWrapper(
            F('approved_at') - F('item__collected_at'),
            output_field=DurationField(),
        )
        approved_q = Q(approved_at__date__range=(start, end))
        rep_agg = reports_qs.aggregate(
            reports_released=Count('item_id', filter=approved_q, distinct=True),
            on_time_reports=Count('item_id', filter=approved_q & Q(approved_at__lte=F('item__due_at')), distinct=True),
            amended_reports=Count('id', filter=approved_q & Q(version_no__gt=1)),
            returned_reports=Count('id', filter=Q(status=Report.RETURNED, released_at__date__range=(start, end))),
            avg_turnaround=Avg(turnaround_expr, filter=approved_q & Q(item__collected_at__isnull=False)),
        )

        released = rep_agg['reports_released']
        on_time = rep_agg['on_time_reports']
        on_time_rate = round(100.0 * on_time / released, 1) if released else None

        ordered_pending = sum(r['ordered_pending'] for r in diag_branch_rows)
        collected_pending = sum(r['collected_pending'] for r in diag_branch_rows)
        in_progress_pending = sum(r['in_progress_pending'] for r in diag_branch_rows)
        in_review_pending = sum(r['in_review_pending'] for r in diag_branch_rows)

        top_tests = [
            {
                'code': row['test__code'],
                'name': row['test__name'],
                'category': row['test__category'],
                'count': row['count'],
                'revenue': _format_money(row['revenue']),
            }
            for row in items_period_qs.exclude(status=TestOrderItem.CANCELLED)
            .order_by()
            .values('test__code', 'test__name', 'test__category')
            .annotate(count=Count('id'), revenue=_money_sum('price'))
            .order_by('-count', 'test__name')[:10]
        ]

        return {
            'orders_count': sum(r['orders_count'] for r in diag_branch_rows),
            'items_ordered': sum(r['items_ordered'] for r in diag_branch_rows),
            'items_cancelled': sum(r['items_cancelled'] for r in diag_branch_rows),
            'pending_counts': {
                'ORDERED': ordered_pending,
                'COLLECTED': collected_pending,
                'IN_PROGRESS': in_progress_pending,
                'IN_REVIEW': in_review_pending,
            },
            'in_progress': collected_pending + in_progress_pending + in_review_pending,
            'overdue': sum(r['overdue'] for r in diag_branch_rows),
            'reports_released': released,
            'on_time_reports': on_time,
            'on_time_rate_percent': on_time_rate,
            'average_turnaround_hours': _to_hours(rep_agg['avg_turnaround']),
            'returned_reports': rep_agg['returned_reports'],
            'amended_reports': rep_agg['amended_reports'],
            'top_tests': top_tests,
        }

    @staticmethod
    def _finance_and_branches_section(
        start,
        end,
        branch_id=None,
        doctors_list=None,
        patient_rows=None,
        diag_branch_rows=None,
    ):
        branches_qs = Branch.objects.filter(is_active=True).select_related('clinic')
        invoices_qs = Invoice.objects.filter(created_at__date__range=(start, end))
        tx_qs = AnalyticsService._transactions_qs(start, end, branch_id)
        appointments_qs = AnalyticsService._appointments_qs(start, end, branch_id)
        reports_qs = Report.objects.filter(approved_at__date__range=(start, end))
        if branch_id:
            branches_qs = branches_qs.filter(pk=branch_id)
            invoices_qs = invoices_qs.filter(branch_id=branch_id)
            reports_qs = reports_qs.filter(item__order__branch_id=branch_id)

        branches_list = list(branches_qs)

        if doctors_list is not None:
            doc_counts = {}
            for doc in doctors_list:
                if doc.branch_id:
                    doc_counts[doc.branch_id] = doc_counts.get(doc.branch_id, 0) + 1
        else:
            doc_qs = Doctor.objects.filter(is_active=True)
            if branch_id:
                doc_qs = doc_qs.filter(branch_id=branch_id)
            doc_counts = dict(doc_qs.order_by().values_list('branch_id').annotate(total=Count('id')))

        if patient_rows is None:
            patient_rows = AnalyticsService._patient_branch_rows(start, end, branch_id)
        new_patients_map = {r['registered_branch_id']: r['new_registrations'] for r in patient_rows}

        if diag_branch_rows is None:
            diag_branch_rows = AnalyticsService._diagnostic_branch_rows(start, end, branch_id)
        diag_map = {r['order__branch_id']: r for r in diag_branch_rows}

        appt_map = {
            row['branch_id']: row
            for row in appointments_qs.order_by().values('branch_id').annotate(
                total=Count('id'),
                completed=Count('id', filter=Q(status=Appointment.COMPLETED)),
                no_show=Count('id', filter=Q(status=Appointment.NO_SHOW)),
            )
        }
        rep_map = dict(
            reports_qs.order_by()
            .values_list('item__order__branch_id')
            .annotate(released=Count('item_id', distinct=True))
        )

        net_paid_expr = F('paid') - F('refunded')
        due_expr = F('total') - net_paid_expr
        refund_due_expr = net_paid_expr - F('total')
        inv_rows = list(
            invoices_qs.order_by().values('branch_id').annotate(
                invoice_count=Count('id'),
                billed_subtotal=_money_sum('subtotal'),
                total_discount=_money_sum('discount'),
                billed_total=_money_sum('total'),
                consultation_billed=_money_sum('total', Q(appointment__isnull=False)),
                diagnostic_billed=_money_sum('total', Q(test_order__isnull=False)),
                outstanding_due=_money_sum(due_expr, Q(total__gt=net_paid_expr)),
                refund_due=_money_sum(refund_due_expr, Q(total__lt=net_paid_expr)),
            )
        )
        inv_map = {r['branch_id']: r for r in inv_rows}

        pay_q = Q(type=Transaction.PAYMENT)
        ref_q = Q(type=Transaction.REFUND)
        tx_rows = list(
            tx_qs.order_by().values('branch_id').annotate(
                collected=_money_sum('amount', pay_q),
                refunded=_money_sum('amount', ref_q),
                cash_net=_money_sum('amount', pay_q & Q(method='CASH')) - _money_sum('amount', ref_q & Q(method='CASH')),
                card_net=_money_sum('amount', pay_q & Q(method='CARD')) - _money_sum('amount', ref_q & Q(method='CARD')),
                mobile_net=(
                    _money_sum('amount', pay_q & Q(method='MOBILE'))
                    - _money_sum('amount', ref_q & Q(method='MOBILE'))
                ),
            )
        )
        tx_map = {r['branch_id']: r for r in tx_rows}

        collected_total = sum((r['collected'] for r in tx_rows), ZERO)
        refunded_total = sum((r['refunded'] for r in tx_rows), ZERO)
        finance = {
            'totals': {
                'invoice_count': sum(r['invoice_count'] for r in inv_rows),
                'billed_subtotal': _format_money(sum((r['billed_subtotal'] for r in inv_rows), ZERO)),
                'total_discount': _format_money(sum((r['total_discount'] for r in inv_rows), ZERO)),
                'billed_total': _format_money(sum((r['billed_total'] for r in inv_rows), ZERO)),
                'consultation_billed': _format_money(sum((r['consultation_billed'] for r in inv_rows), ZERO)),
                'diagnostic_billed': _format_money(sum((r['diagnostic_billed'] for r in inv_rows), ZERO)),
                'collected': _format_money(collected_total),
                'refunded': _format_money(refunded_total),
                'net_revenue': _format_money(collected_total - refunded_total),
                'outstanding_due': _format_money(sum((r['outstanding_due'] for r in inv_rows), ZERO)),
                'refund_due': _format_money(sum((r['refund_due'] for r in inv_rows), ZERO)),
            },
            'by_method': {
                'CASH': _format_money(sum((r['cash_net'] for r in tx_rows), ZERO)),
                'CARD': _format_money(sum((r['card_net'] for r in tx_rows), ZERO)),
                'MOBILE': _format_money(sum((r['mobile_net'] for r in tx_rows), ZERO)),
            },
        }

        branches = []
        for branch in branches_list:
            ap = appt_map.get(branch.pk, {})
            dg = diag_map.get(branch.pk, {})
            inv = inv_map.get(branch.pk, {})
            tx = tx_map.get(branch.pk, {})
            b_collected = tx.get('collected', ZERO)
            b_refunded = tx.get('refunded', ZERO)
            branches.append({
                'id': branch.pk,
                'name': branch.name,
                'code': branch.code,
                'clinic_name': branch.clinic.name,
                'active_doctors': doc_counts.get(branch.pk, 0),
                'new_patients': new_patients_map.get(branch.pk, 0),
                'appointments_total': ap.get('total', 0),
                'visits_completed': ap.get('completed', 0),
                'no_show': ap.get('no_show', 0),
                'tests_ordered': dg.get('items_ordered', 0),
                'reports_released': rep_map.get(branch.pk, 0),
                'overdue_samples': dg.get('overdue', 0),
                'billed_total': _format_money(inv.get('billed_total', ZERO)),
                'total_discount': _format_money(inv.get('total_discount', ZERO)),
                'collected': _format_money(b_collected),
                'refunded': _format_money(b_refunded),
                'net_revenue': _format_money(b_collected - b_refunded),
                'outstanding_due': _format_money(inv.get('outstanding_due', ZERO)),
                'refund_due': _format_money(inv.get('refund_due', ZERO)),
            })

        return finance, branches

    @staticmethod
    def overview(start, end, branch_id=None):
        doctors_qs = Doctor.objects.filter(is_active=True).select_related('user', 'branch', 'clinic')
        if branch_id:
            doctors_qs = doctors_qs.filter(branch_id=branch_id)
        doctors_list = list(doctors_qs)

        patient_rows = AnalyticsService._patient_branch_rows(start, end, branch_id)
        diag_branch_rows = AnalyticsService._diagnostic_branch_rows(start, end, branch_id)

        operations = AnalyticsService._operations_section(start, end, branch_id)
        diagnostics = AnalyticsService._diagnostics_section(
            start, end, branch_id, diag_branch_rows=diag_branch_rows,
        )
        patients = AnalyticsService._patients_section(
            start,
            end,
            branch_id,
            patient_rows=patient_rows,
            total_visits=operations['total_appointments'],
            total_orders=diagnostics['orders_count'],
        )
        doctors = AnalyticsService._doctors_section(start, end, branch_id, doctors_list=doctors_list)
        finance, branches = AnalyticsService._finance_and_branches_section(
            start,
            end,
            branch_id,
            doctors_list=doctors_list,
            patient_rows=patient_rows,
            diag_branch_rows=diag_branch_rows,
        )
        return {
            'period': AnalyticsService._period_meta(start, end, branch_id),
            'operations': operations,
            'patients': patients,
            'doctors': doctors,
            'diagnostics': diagnostics,
            'finance': finance,
            'branches': branches,
        }

    @staticmethod
    def daily_operations(start, end, branch_id=None):
        return {
            'period': AnalyticsService._period_meta(start, end, branch_id),
            'operations': AnalyticsService._operations_section(start, end, branch_id),
        }

    @staticmethod
    def patient_activity(start, end, branch_id=None):
        rows = AnalyticsService._patient_branch_rows(start, end, branch_id)
        by_branch = [
            {
                'branch_id': r['registered_branch_id'],
                'branch_name': r['registered_branch__name'] or 'Unassigned',
                'total_registered': r['total_registered'],
                'new_registrations': r['new_registrations'],
            }
            for r in rows
        ]
        return {
            'period': AnalyticsService._period_meta(start, end, branch_id),
            'patients': AnalyticsService._patients_section(start, end, branch_id, patient_rows=rows),
            'by_branch': sorted(by_branch, key=lambda b: b['branch_name']),
        }

    @staticmethod
    def doctor_availability(start, end, branch_id=None):
        return {
            'period': AnalyticsService._period_meta(start, end, branch_id),
            'doctors': AnalyticsService._doctors_section(start, end, branch_id),
        }

    @staticmethod
    def diagnostic_performance(start, end, branch_id=None):
        return {
            'period': AnalyticsService._period_meta(start, end, branch_id),
            'diagnostics': AnalyticsService._diagnostics_section(start, end, branch_id),
        }

    @staticmethod
    def branch_performance(start, end, branch_id=None):
        finance, branches = AnalyticsService._finance_and_branches_section(start, end, branch_id)
        return {
            'period': AnalyticsService._period_meta(start, end, branch_id),
            'finance': finance,
            'branches': branches,
        }
