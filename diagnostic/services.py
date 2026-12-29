from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from django.http import Http404
from django.utils import timezone

from api.exceptions import BusinessRuleError, ConflictError
from api.permissions import can_use_branch
from appointment.models import Appointment
from audit.services import AuditService
from diagnostic.models import Report, SampleLog, Test, TestOrder, TestOrderItem
from notification.models import Notification
from notification.services import NotificationService
from users.models import User


class DiagnosticService:
    @staticmethod
    def _check_version(item, expected_version):
        if expected_version is not None and item.version != expected_version:
            raise ConflictError(
                'This sample was updated by someone else. Please reload and try again.',
                code='version_conflict',
                current_version=item.version,
            )

    @staticmethod
    @transaction.atomic
    def create_order(actor, patient, branch, test_ids, appointment=None, referred_by=None):
        if not can_use_branch(actor, branch.pk):
            raise BusinessRuleError('You can only order tests at your own branch.', code='other_branch')
        if (
            not actor.is_superuser
            and actor.role == User.DOCTOR
            and not Appointment.objects.filter(patient=patient, doctor__user=actor).exists()
        ):
            raise BusinessRuleError('You can only order tests for your own patients.', code='not_your_patient')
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
                SampleLog.objects.bulk_create([
                    SampleLog(
                        item=item,
                        from_status='',
                        to_status=TestOrderItem.ORDERED,
                        actor=actor,
                        note=f'Ordered at {branch.name} branch',
                    )
                    for item in items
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
        from billing.services import BillingService
        BillingService.bill_test_order(order, items)
        order.patient = patient
        order.branch = branch
        order.referred_by = doctor
        order._prefetched_objects_cache = {'items': items}
        AuditService.record(
            actor,
            'tests.ordered',
            order,
            changes={'tests': [t.name for t in tests]},
            branch_id=branch.pk,
        )
        return order

    @staticmethod
    def _lock_item(actor, item_id, version=None):
        try:
            item = (
                TestOrderItem.objects.select_for_update(of=('self',))
                .select_related('test', 'order__patient', 'order__branch', 'assigned_to')
                .get(pk=item_id)
            )
        except (TestOrderItem.DoesNotExist, ValueError):
            raise Http404('Test item not found.')
        if not can_use_branch(actor, item.order.branch_id):
            raise Http404('Test item not found.')
        DiagnosticService._check_version(item, version)
        return item

    @staticmethod
    def _attach_reports(item, reports=None):
        if reports is None:
            reports = list(
                Report.objects.filter(item=item)
                .select_related('prepared_by', 'reviewed_by')
                .order_by('-version_no')
            )
        item._prefetched_objects_cache = {'reports': reports}
        return item

    @staticmethod
    def _move(actor, item, new_status, note='', **fields):
        allowed = TestOrderItem.TRANSITIONS.get(item.status, set())
        if new_status not in allowed:
            raise ConflictError(
                f'This test is currently "{item.get_status_display()}" and cannot move to {new_status}.',
                code='invalid_status',
                current_status=item.status,
            )
        before = item.status
        item.status = new_status
        item.note = note[:300]
        item.version += 1
        update_fields = ['status', 'note', 'version', 'updated_at']
        for field, value in fields.items():
            setattr(item, field, value)
            update_fields.append(field)
        try:
            with transaction.atomic():
                item.save(update_fields=update_fields)
                SampleLog.objects.create(
                    item=item,
                    from_status=before,
                    to_status=new_status,
                    actor=actor,
                    note=note[:300],
                )
        except IntegrityError:
            raise ConflictError('Conflicting update on this test item.', code='item_conflict')
        AuditService.record(
            actor,
            f'sample.{new_status.lower()}',
            item,
            changes={'status': [before, new_status]},
            reason=note,
            branch_id=item.order.branch_id,
        )
        return item

    @staticmethod
    @transaction.atomic
    def collect_sample(actor, item_id, version=None):
        item = DiagnosticService._lock_item(actor, item_id, version=version)
        now = timezone.now()
        attempt = int(item.sample_code.rsplit('-', 1)[1]) + 1 if item.sample_code else 1
        sample_code = f'{item.order.branch.code}-{item.pk:06d}-{attempt}'
        item = DiagnosticService._move(
            actor,
            item,
            TestOrderItem.COLLECTED,
            note=f'Sample collected ({sample_code})',
            sample_code=sample_code,
            collected_at=now,
            due_at=now + timedelta(hours=item.test.turnaround_hours),
        )
        return DiagnosticService._attach_reports(item, [])

    @staticmethod
    @transaction.atomic
    def start_test(actor, item_id, version=None):
        item = DiagnosticService._lock_item(actor, item_id, version=version)
        if item.status != TestOrderItem.COLLECTED:
            raise ConflictError('This sample is not waiting to be started.', code='invalid_status')
        item = DiagnosticService._move(
            actor,
            item,
            TestOrderItem.IN_PROGRESS,
            note='Sample claimed for lab testing',
            assigned_to=actor,
        )
        item.assigned_to = actor
        return DiagnosticService._attach_reports(item, [])

    @staticmethod
    @transaction.atomic
    def reject_sample(actor, item_id, reason, version=None):
        item = DiagnosticService._lock_item(actor, item_id, version=version)
        if Report.objects.filter(item=item, status=Report.READY).exists():
            raise BusinessRuleError(
                'An approved report already exists for this test. Order a new test instead.',
                code='report_already_released',
            )
        item = DiagnosticService._move(
            actor,
            item,
            TestOrderItem.ORDERED,
            note=reason,
            assigned_to=None,
            due_at=None,
        )
        AuditService.record(
            actor,
            'sample.rejected',
            item,
            reason=reason,
            branch_id=item.order.branch_id,
        )
        NotificationService.notify(
            patient_id=item.order.patient_id,
            title='New Sample Required',
            body=(
                f'We could not process your {item.test.name} sample ({reason}). '
                f'Please visit {item.order.branch.name} branch to provide a fresh sample at no extra charge.'
            ),
            kind=Notification.URGENT,
        )
        return DiagnosticService._attach_reports(item, [])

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
    def submit_results(actor, item_id, values, remarks='', version=None):
        item = DiagnosticService._lock_item(actor, item_id, version=version)
        if item.status != TestOrderItem.IN_PROGRESS:
            raise ConflictError(
                f'Test must be in lab before submitting results (currently "{item.get_status_display()}").',
                code='invalid_status',
            )
        results = DiagnosticService.evaluate(item.test, values)
        last_version = (
            Report.objects.filter(item=item)
            .order_by('-version_no')
            .values_list('version_no', flat=True)
            .first()
        )
        try:
            with transaction.atomic():
                report = Report.objects.create(
                    item=item,
                    version_no=(last_version or 0) + 1,
                    status=Report.SUBMITTED,
                    results=results,
                    remarks=remarks,
                    prepared_by=actor,
                )
        except IntegrityError:
            raise ConflictError('Report version conflict. Please retry.', code='report_conflict')

        item = DiagnosticService._move(
            actor,
            item,
            TestOrderItem.IN_REVIEW,
            note=f'Results v{report.version_no} submitted for approval',
        )
        report.prepared_by = actor
        AuditService.record(
            actor,
            'report.submitted',
            report,
            changes={'version_no': report.version_no},
            branch_id=item.order.branch_id,
        )
        return DiagnosticService._attach_reports(item, [report])

    @staticmethod
    @transaction.atomic
    def approve_report(actor, item_id, version=None):
        item = DiagnosticService._lock_item(actor, item_id, version=version)
        report = (
            Report.objects.filter(item=item, status=Report.SUBMITTED)
            .select_related('prepared_by')
            .order_by('-version_no')
            .first()
        )
        if item.status != TestOrderItem.IN_REVIEW or report is None:
            raise ConflictError('No submitted report is waiting for approval.', code='invalid_status')
        if report.prepared_by_id == actor.pk:
            raise BusinessRuleError(
                'You submitted these results, so another authorized reviewer must approve them.',
                code='four_eyes',
            )

        now = timezone.now()
        superseded = Report.objects.filter(item=item, status=Report.READY).update(status=Report.SUPERSEDED)
        report.status = Report.READY
        report.reviewed_by = actor
        report.approved_at = now
        try:
            with transaction.atomic():
                report.save(update_fields=['status', 'reviewed_by', 'approved_at'])
        except IntegrityError:
            raise ConflictError('Could not approve report due to a conflict.', code='report_conflict')

        item = DiagnosticService._move(
            actor,
            item,
            TestOrderItem.READY,
            note=f'Report v{report.version_no} approved and released',
        )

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
        report.reviewed_by = actor
        AuditService.record(
            actor,
            'report.approved',
            report,
            changes={'version_no': report.version_no},
            branch_id=item.order.branch_id,
        )
        return DiagnosticService._attach_reports(item, [report])

    @staticmethod
    @transaction.atomic
    def send_back(actor, item_id, reason, version=None):
        item = DiagnosticService._lock_item(actor, item_id, version=version)
        report = (
            Report.objects.filter(item=item, status=Report.SUBMITTED)
            .select_related('prepared_by')
            .order_by('-version_no')
            .first()
        )
        if item.status != TestOrderItem.IN_REVIEW or report is None:
            raise ConflictError('This test is not waiting for review.', code='invalid_status')
        if report.prepared_by_id == actor.pk:
            raise BusinessRuleError(
                'You submitted these results; another reviewer must review them.',
                code='four_eyes',
            )

        report.status = Report.RETURNED
        report.reviewed_by = actor
        report.review_note = reason[:300]
        report.save(update_fields=['status', 'reviewed_by', 'review_note'])

        item = DiagnosticService._move(actor, item, TestOrderItem.IN_PROGRESS, note=reason)
        report.reviewed_by = actor
        AuditService.record(
            actor,
            'report.returned',
            report,
            changes={'version_no': report.version_no},
            reason=reason,
            branch_id=item.order.branch_id,
        )
        return DiagnosticService._attach_reports(item, [report])

    @staticmethod
    @transaction.atomic
    def amend_report(actor, item_id, reason, version=None):
        item = DiagnosticService._lock_item(actor, item_id, version=version)
        if item.status not in (TestOrderItem.READY, TestOrderItem.DELIVERED):
            raise ConflictError('Only an approved report can be amended.', code='invalid_status')
        item = DiagnosticService._move(
            actor,
            item,
            TestOrderItem.IN_PROGRESS,
            note=f'Amendment requested: {reason}',
            delivered_at=None,
        )
        NotificationService.notify(
            patient_id=item.order.patient_id,
            title='Report Being Corrected',
            body=(
                f'Your {item.test.name} report is being corrected. Please do not rely on the current '
                f'version; we will let you know when the corrected report is ready.'
            ),
            kind=Notification.URGENT,
        )
        AuditService.record(
            actor,
            'report.amended',
            item,
            reason=reason,
            branch_id=item.order.branch_id,
        )
        return DiagnosticService._attach_reports(item)

    @staticmethod
    @transaction.atomic
    def mark_delivered(actor, item_id, version=None):
        item = DiagnosticService._lock_item(actor, item_id, version=version)
        item = DiagnosticService._move(
            actor,
            item,
            TestOrderItem.DELIVERED,
            note='Report collected by patient',
            delivered_at=timezone.now(),
        )
        return DiagnosticService._attach_reports(item)

    @staticmethod
    @transaction.atomic
    def cancel_item(actor, item_id, reason='', version=None):
        item = DiagnosticService._lock_item(actor, item_id, version=version)
        item = DiagnosticService._move(actor, item, TestOrderItem.CANCELLED, note=reason)
        from billing.services import BillingService
        BillingService.cancel_test_charge(actor, item, reason=reason)
        return DiagnosticService._attach_reports(item, [])

    @staticmethod
    def summary(queryset):
        raw_counts = dict(queryset.order_by().values_list('status').annotate(total=Count('id')))
        counts = {key: raw_counts.get(key, 0) for key, _ in TestOrderItem.STATUS_CHOICES}
        pending_total = sum(counts[key] for key in TestOrderItem.PENDING_STATUSES)
        overdue = queryset.filter(
            status__in=TestOrderItem.OVERDUE_STATUSES,
            due_at__lt=timezone.now(),
        ).count()
        return {
            'counts': counts,
            'pending_total': pending_total,
            'overdue': overdue,
        }
