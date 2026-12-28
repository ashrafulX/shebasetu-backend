from rest_framework import serializers

from clinic.models import Branch
from diagnostic.models import Report, Test, TestOrder, TestOrderItem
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
    branch_name = serializers.CharField(source='item.order.branch.name', read_only=True)
    abnormal_count = serializers.SerializerMethodField()

    class Meta:
        model = Report
        fields = [
            'id', 'test_name', 'branch_name', 'version_no', 'status',
            'results', 'remarks', 'abnormal_count', 'released_at',
        ]

    def get_abnormal_count(self, report):
        return sum(row.get('flag') in ('LOW', 'HIGH') for row in report.results)


class ReportSerializer(ReportHistorySerializer):
    patient_name = serializers.CharField(source='item.order.patient.full_name', read_only=True)
    patient_mrn = serializers.CharField(source='item.order.patient.mrn', read_only=True)
    sample_code = serializers.CharField(source='item.sample_code', read_only=True)
    sample_type = serializers.CharField(source='item.test.sample_type', read_only=True)
    collected_at = serializers.DateTimeField(source='item.collected_at', read_only=True)
    prepared_by_name = serializers.CharField(source='prepared_by.get_full_name', read_only=True)

    class Meta(ReportHistorySerializer.Meta):
        fields = ReportHistorySerializer.Meta.fields + [
            'patient_name', 'patient_mrn', 'sample_code', 'sample_type',
            'collected_at', 'prepared_by_name', 'first_viewed_at',
        ]


class LabItemSerializer(serializers.ModelSerializer):
    order_id = serializers.UUIDField(source='order.id', read_only=True)
    test_name = serializers.CharField(source='test.name', read_only=True)
    patient_name = serializers.CharField(source='order.patient.full_name', read_only=True)
    patient_mrn = serializers.CharField(source='order.patient.mrn', read_only=True)
    branch_name = serializers.CharField(source='order.branch.name', read_only=True)
    status_label = serializers.CharField(source='get_status_display', read_only=True)
    latest_report = serializers.SerializerMethodField()

    class Meta:
        model = TestOrderItem
        fields = [
            'id', 'order_id', 'test', 'test_name', 'price',
            'patient_name', 'patient_mrn', 'branch_name',
            'status', 'status_label', 'sample_code',
            'collected_at', 'due_at', 'delivered_at', 'note',
            'version', 'latest_report',
        ]

    def get_latest_report(self, item):
        reports = list(item.reports.all())
        if not reports:
            return None
        report = reports[0]
        return {
            'id': str(report.id),
            'version_no': report.version_no,
            'status': report.status,
            'results': report.results,
            'remarks': report.remarks,
            'released_at': report.released_at,
        }


class TestOrderItemBriefSerializer(serializers.ModelSerializer):
    test_name = serializers.CharField(source='test.name', read_only=True)
    status_label = serializers.CharField(source='get_status_display', read_only=True)
    report_id = serializers.SerializerMethodField()

    class Meta:
        model = TestOrderItem
        fields = ['id', 'test', 'test_name', 'price', 'status', 'status_label', 'sample_code', 'due_at', 'report_id']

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


class ReleaseReportSerializer(serializers.Serializer):
    values = serializers.DictField(child=serializers.CharField(max_length=100, allow_blank=True))
    remarks = serializers.CharField(max_length=2000, required=False, allow_blank=True, default='')


class CancelTestItemSerializer(serializers.Serializer):
    reason = serializers.CharField(max_length=300, required=False, allow_blank=True, default='')
