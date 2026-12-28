from django_filters.rest_framework import DjangoFilterBackend
from rest_framework.filters import SearchFilter
from rest_framework.viewsets import ReadOnlyModelViewSet

from api.pagination import DefaultPagination
from api.permissions import IsSuperuser, is_schema_view
from audit.models import AuditLog
from audit.serializers import AuditLogSerializer

# Create your views here.


class AuditLogViewSet(ReadOnlyModelViewSet):
    serializer_class = AuditLogSerializer
    permission_classes = [IsSuperuser]
    pagination_class = DefaultPagination
    filter_backends = [DjangoFilterBackend, SearchFilter]
    filterset_fields = ['action', 'actor_role', 'object_type', 'object_id', 'branch']
    search_fields = ['actor_label', 'object_label', 'action', 'reason', 'ip_address']

    def get_queryset(self):
        if is_schema_view(self):
            return AuditLog.objects.none()
        return AuditLog.objects.select_related('branch')
