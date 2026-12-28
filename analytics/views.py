from drf_yasg.utils import swagger_auto_schema
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.viewsets import ViewSet

from analytics.serializers import AnalyticsQuerySerializer
from analytics.services import AnalyticsService
from api.permissions import IsSuperuser

# Create your views here.


class AnalyticsViewSet(ViewSet):
    permission_classes = [IsSuperuser]

    def _params(self, request):
        query = AnalyticsQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        data = query.validated_data
        branch = data.get('branch')
        return data['start'], data['end'], branch.pk if branch else None

    @swagger_auto_schema(query_serializer=AnalyticsQuerySerializer)
    def list(self, request):
        start, end, branch_id = self._params(request)
        return Response(AnalyticsService.overview(start, end, branch_id), status=status.HTTP_200_OK)

    @swagger_auto_schema(query_serializer=AnalyticsQuerySerializer)
    @action(detail=False, methods=['get'], url_path='daily-operations')
    def daily_operations(self, request):
        start, end, branch_id = self._params(request)
        return Response(AnalyticsService.daily_operations(start, end, branch_id), status=status.HTTP_200_OK)

    @swagger_auto_schema(query_serializer=AnalyticsQuerySerializer)
    @action(detail=False, methods=['get'], url_path='patient-activity')
    def patient_activity(self, request):
        start, end, branch_id = self._params(request)
        return Response(AnalyticsService.patient_activity(start, end, branch_id), status=status.HTTP_200_OK)

    @swagger_auto_schema(query_serializer=AnalyticsQuerySerializer)
    @action(detail=False, methods=['get'], url_path='doctor-availability')
    def doctor_availability(self, request):
        start, end, branch_id = self._params(request)
        return Response(AnalyticsService.doctor_availability(start, end, branch_id), status=status.HTTP_200_OK)

    @swagger_auto_schema(query_serializer=AnalyticsQuerySerializer)
    @action(detail=False, methods=['get'], url_path='diagnostic-performance')
    def diagnostic_performance(self, request):
        start, end, branch_id = self._params(request)
        return Response(AnalyticsService.diagnostic_performance(start, end, branch_id), status=status.HTTP_200_OK)

    @swagger_auto_schema(query_serializer=AnalyticsQuerySerializer)
    @action(detail=False, methods=['get'], url_path='branch-performance')
    def branch_performance(self, request):
        start, end, branch_id = self._params(request)
        return Response(AnalyticsService.branch_performance(start, end, branch_id), status=status.HTTP_200_OK)
