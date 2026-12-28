from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.db import IntegrityError, transaction
from django.http import Http404
from django.utils import timezone

from api.exceptions import BusinessRuleError, ConflictError
from diagnostic.models import Report, Test, TestOrder, TestOrderItem
from notification.models import Notification
from notification.services import NotificationService


class DiagnosticService:
    @staticmethod
    @transaction.atomic
    def create_order(actor, patient, branch, test_ids, appointment=None, referred_by=None):
        if not branch.is_active:
            raise BusinessRuleError('Selected branch is not active.', code='branch_inactive')

        ids = list(dict.fromkeys(test_ids))
        tests = list(Test.objects.filter(pk__in=ids, is_active=True))
        if not ids or len(tests) != len(ids):
            raise BusinessRuleError('One or more selected tests are not available.', code='invalid_tests')

        doctor = referred_by or (appointment.doctor if appointment else None)
        try:
            with transaction.atomic():
                order = TestOrder.objects.create(
                    patient=patient,
                    branch=branch,
                    appointment=appointment,
                    referred_by=doctor,
                    created_by=actor,
                )
                items = TestOrderItem.objects.bulk_create([
                    TestOrderItem(order=order, test=test, price=test.price)
                    for test in tests
                ])
        except IntegrityError:
            raise ConflictError('Could not create test order due to duplicate tests.', code='order_conflict')

        NotificationService.notify(
            patient_id=patient.pk,
            title='Tests Ordered',
            body=(
                f'{len(tests)} diagnostic test(s) were ordered for you. '
                f'Please visit the sample desk at {branch.name} branch.'
            ),
            kind=Notification.INFO,
        )

        tests_by_id = {t.pk: t for t in tests}
        for item in items:
            item.test = tests_by_id[item.test_id]
            item._prefetched_objects_cache = {'reports': []}
        order.patient = patient
        order.branch = branch
        order.referred_by = doctor
        order._prefetched_objects_cache = {'items': items}
        return order

    @staticmethod
    def _lock_item(item_id):
        try:
            return (
                TestOrderItem.objects.select_for_update(of=('self',))
                .select_related('test', 'order__patient', 'order__branch')
                .get(pk=item_id)
            )
        except (TestOrderItem.DoesNotExist, ValueError):
            raise Http404('Test item not found.')

    @staticmethod
    def _move(item, new_status, **fields):
        allowed = TestOrderItem.TRANSITIONS.get(item.status, set())
        if new_status not in allowed:
            raise ConflictError(
                f'This test is currently "{item.get_status_display()}" and cannot move to {new_status}.',
                code='invalid_status',
                current_status=item.status,
            )
        item.status = new_status
        item.version += 1
        update_fields = ['status', 'version', 'updated_at']
        for field, value in fields.items():
            setattr(item, field, value)
            update_fields.append(field)
        try:
            with transaction.atomic():
                item.save(update_fields=update_fields)
        except IntegrityError:
            raise ConflictError('Conflicting update on this test item.', code='item_conflict')
        return item

    @staticmethod
    @transaction.atomic
    def collect_sample(actor, item_id):
        item = DiagnosticService._lock_item(item_id)
        now = timezone.now()
        attempt = int(item.sample_code.rsplit('-', 1)[1]) + 1 if item.sample_code else 1
        sample_code = f'{item.order.branch.code}-{item.pk:06d}-{attempt}'
        item = DiagnosticService._move(
            item,
            TestOrderItem.COLLECTED,
            sample_code=sample_code,
            collected_at=now,
            due_at=now + timedelta(hours=item.test.turnaround_hours),
        )
        item._prefetched_objects_cache = {'reports': []}
        return item

    @staticmethod
    @transaction.atomic
    def start_test(actor, item_id):
        item = DiagnosticService._lock_item(item_id)
        item = DiagnosticService._move(item, TestOrderItem.IN_PROGRESS)
        item._prefetched_objects_cache = {'reports': []}
        return item

    @staticmethod
    def evaluate(test, values):
        results = []
        errors = {}
        for param in test.parameters:
            name = param['name']
            raw = str(values.get(name, '')).strip()
            low = param.get('low')
            high = param.get('high')
            flag = ''
            if not raw:
                errors[name] = 'This value is required.'
                continue
            if low is not None or high is not None:
                try:
                    num = Decimal(raw)
                    if not num.is_finite() or num < 0:
                        raise InvalidOperation
                except InvalidOperation:
                    errors[name] = 'Enter a valid non-negative number.'
                    continue
                if low is not None and num < Decimal(str(low)):
                    flag = 'LOW'
                elif high is not None and num > Decimal(str(high)):
                    flag = 'HIGH'
                else:
                    flag = 'NORMAL'
            results.append({
                'name': name,
                'value': raw[:100],
                'unit': param.get('unit', ''),
                'low': low,
                'high': high,
                'flag': flag,
            })

        if errors:
            first_key, first_msg = next(iter(errors.items()))
            raise BusinessRuleError(
                f'{first_key}: {first_msg}',
                code='invalid_results',
                errors=errors,
            )
        return results

    @staticmethod
    @transaction.atomic
    def release_report(actor, item_id, values, remarks=''):
        item = DiagnosticService._lock_item(item_id)
        if item.status != TestOrderItem.IN_PROGRESS:
            raise ConflictError(
                f'Test must be in lab before releasing a report (currently "{item.get_status_display()}").',
                code='invalid_status',
            )

        results = DiagnosticService.evaluate(item.test, values)
        last_version = (
            Report.objects.filter(item=item)
            .order_by('-version_no')
            .values_list('version_no', flat=True)
            .first()
        )
        superseded = Report.objects.filter(item=item, status=Report.READY).update(status=Report.SUPERSEDED)
        try:
            with transaction.atomic():
                report = Report.objects.create(
                    item=item,
                    version_no=(last_version or 0) + 1,
                    status=Report.READY,
                    results=results,
                    remarks=remarks,
                    prepared_by=actor,
                )
        except IntegrityError:
            raise ConflictError('Report version conflict. Please retry.', code='report_conflict')

        item = DiagnosticService._move(item, TestOrderItem.READY)
        branch_name = item.order.branch.name
        title = 'Updated Report Ready for Collection' if superseded else 'Report Ready for Collection'
        body = (
            f'Your {item.test.name} report is ready to collect at {branch_name} branch, '
            f'or you can view it anytime in your profile.'
        )
        NotificationService.notify(
            patient_id=item.order.patient_id,
            title=title,
            body=body,
            kind=Notification.URGENT,
        )
        report.prepared_by = actor
        item._prefetched_objects_cache = {'reports': [report]}
        return item

    @staticmethod
    @transaction.atomic
    def mark_delivered(actor, item_id):
        item = DiagnosticService._lock_item(item_id)
        item = DiagnosticService._move(item, TestOrderItem.DELIVERED, delivered_at=timezone.now())
        item._prefetched_objects_cache = {
            'reports': list(Report.objects.filter(item=item).select_related('prepared_by').order_by('-version_no'))
        }
        return item

    @staticmethod
    @transaction.atomic
    def cancel_item(actor, item_id, reason=''):
        item = DiagnosticService._lock_item(item_id)
        item = DiagnosticService._move(item, TestOrderItem.CANCELLED, note=reason[:300])
        item._prefetched_objects_cache = {'reports': []}
        return item
