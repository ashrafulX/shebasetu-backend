from django.utils import timezone
from rest_framework import serializers

from api.permissions import is_front_desk
from clinic.models import Branch
from diagnostic.models import Report, SampleLog, Test, TestOrder, TestOrderItem
from patient.models import Patient


class TestSerializer(serializers.ModelSerializer):
    class Meta:
        model = Test
        fields = [
            'id', 'code', 'name', 'category', 'sample_type',
            'price', 'turnaround_hours', 'parameters', 'is_active',
        ]
        read_only_fields = ['is_active']


class ReportHistorySerializer(serializers.ModelSerializer):
    test_name = serializers.CharField(source='item.test.name', read_only=True)
    branch = serializers.IntegerField(source='item.order.branch_id', read_only=True)
    branch_name = serializers.CharField(source='item.order.branch.name', read_only=True)
    abnormal_count = serializers.SerializerMethodField()
    under_revision = serializers.SerializerMethodField()

    class Meta:
        model = Report
        fields = [
            'id', 'test_name', 'branch', 'branch_name', 'version_no', 'status',
            'results', 'remarks', 'abnormal_count', 'under_revision',
            'approved_at', 'released_at',
        ]

    def to_representation(self, report):
        data = super().to_representation(report)
        if self.context.get('hide_results'):
            for field in ('results', 'remarks', 'abnormal_count'):
                data.pop(field)
        return data

    def get_under_revision(self, report):
        return report.status == Report.READY and report.item.status not in (
            TestOrderItem.READY, TestOrderItem.DELIVERED,
        )

    def get_abnormal_count(self, report):
        return sum(row.get('flag') in ('LOW', 'HIGH') for row in report.results)


class ReportSerializer(ReportHistorySerializer):
    patient_name = serializers.CharField(source='item.order.patient.full_name', read_only=True)
    patient_mrn = serializers.CharField(source='item.order.patient.mrn', read_only=True)
    sample_code = serializers.CharField(source='item.sample_code', read_only=True)
    sample_type = serializers.CharField(source='item.test.sample_type', read_only=True)
    collected_at = serializers.DateTimeField(source='item.collected_at', read_only=True)
    prepared_by_name = serializers.CharField(source='prepared_by.get_full_name', read_only=True)
    reviewed_by_name = serializers.CharField(source='reviewed_by.get_full_name', default=None, read_only=True)

    class Meta(ReportHistorySerializer.Meta):
        fields = ReportHistorySerializer.Meta.fields + [
            'patient_name', 'patient_mrn', 'sample_code', 'sample_type',
            'collected_at', 'prepared_by_name', 'reviewed_by_name',
            'review_note', 'first_viewed_at',
        ]


class SampleLogSerializer(serializers.ModelSerializer):
    actor_name = serializers.CharField(source='actor.get_full_name', read_only=True)

    class Meta:
        model = SampleLog
        fields = ['id', 'from_status', 'to_status', 'actor_name', 'note', 'created_at']


class LabItemSerializer(serializers.ModelSerializer):
    order_id = serializers.UUIDField(source='order.id', read_only=True)
    test_name = serializers.CharField(source='test.name', read_only=True)
    sample_type = serializers.CharField(source='test.sample_type', read_only=True)
    parameters = serializers.JSONField(source='test.parameters', read_only=True)
    patient_name = serializers.CharField(source='order.patient.full_name', read_only=True)
    patient_mrn = serializers.CharField(source='order.patient.mrn', read_only=True)
    branch_name = serializers.CharField(source='order.branch.name', read_only=True)
    status_label = serializers.CharField(source='get_status_display', read_only=True)
    assigned_to_name = serializers.CharField(source='assigned_to.get_full_name', default=None, read_only=True)
    is_overdue = serializers.SerializerMethodField()
    latest_report = serializers.SerializerMethodField()

    class Meta:
        model = TestOrderItem
        fields = [
            'id', 'order_id', 'test', 'test_name', 'sample_type', 'parameters', 'price',
            'patient_name', 'patient_mrn', 'branch_name',
            'status', 'status_label', 'sample_code',
            'collected_at', 'due_at', 'delivered_at',
            'assigned_to', 'assigned_to_name', 'is_overdue',
            'note', 'version', 'latest_report',
        ]

    def get_is_overdue(self, item):
        return bool(
            item.due_at
            and item.status in TestOrderItem.OVERDUE_STATUSES
            and item.due_at < timezone.now()
        )

    def get_latest_report(self, item):
        reports = list(item.reports.all())
        if not reports:
            return None
        report = reports[0]
        data = {
            'id': str(report.id),
            'version_no': report.version_no,
            'status': report.status,
            'results': report.results,
            'remarks': report.remarks,
            'review_note': report.review_note,
            'prepared_by_name': report.prepared_by.get_full_name(),
            'reviewed_by_name': report.reviewed_by.get_full_name() if report.reviewed_by else None,
            'approved_at': report.approved_at,
            'released_at': report.released_at,
        }
        request = self.context.get('request')
        if request is not None and is_front_desk(request.user):
            for field in ('results', 'remarks', 'review_note'):
                data.pop(field)
        return data


class TestOrderItemBriefSerializer(serializers.ModelSerializer):
    test_name = serializers.CharField(source='test.name', read_only=True)
    status_label = serializers.CharField(source='get_status_display', read_only=True)
    report_id = serializers.SerializerMethodField()

    class Meta:
        model = TestOrderItem
        fields = [
            'id', 'test', 'test_name', 'price', 'status',
            'status_label', 'sample_code', 'due_at', 'version', 'report_id',
        ]

    def get_report_id(self, item):
        live = next((r for r in item.reports.all() if r.status == Report.READY), None)
        return str(live.pk) if live else None


class TestOrderSerializer(serializers.ModelSerializer):
    patient_name = serializers.CharField(source='patient.full_name', read_only=True)
    patient_mrn = serializers.CharField(source='patient.mrn', read_only=True)
    branch_name = serializers.CharField(source='branch.name', read_only=True)
    referred_by_name = serializers.CharField(source='referred_by.name', default=None, read_only=True)
    items = TestOrderItemBriefSerializer(many=True, read_only=True)

    class Meta:
        model = TestOrder
        fields = [
            'id', 'patient', 'patient_name', 'patient_mrn',
            'branch', 'branch_name', 'referred_by_name',
            'created_at', 'items',
        ]


class CreateTestOrderSerializer(serializers.Serializer):
    patient = serializers.PrimaryKeyRelatedField(queryset=Patient.objects.all())
    branch = serializers.PrimaryKeyRelatedField(queryset=Branch.objects.select_related('clinic'))
    test_ids = serializers.ListField(child=serializers.IntegerField(), min_length=1, max_length=30)


class VersionSerializer(serializers.Serializer):
    version = serializers.IntegerField(required=False, allow_null=True, default=None)


class VersionReasonSerializer(VersionSerializer):
    reason = serializers.CharField(max_length=300)


class SubmitResultsSerializer(VersionSerializer):
    values = serializers.DictField(child=serializers.CharField(max_length=100, allow_blank=True))
    remarks = serializers.CharField(max_length=2000, required=False, allow_blank=True, default='')


class CancelTestItemSerializer(VersionSerializer):
    reason = serializers.CharField(max_length=300, required=False, allow_blank=True, default='')
