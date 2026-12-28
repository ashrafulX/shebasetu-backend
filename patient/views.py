from rest_framework.filters import SearchFilter
from rest_framework.permissions import IsAdminUser, IsAuthenticated
from rest_framework.viewsets import ModelViewSet

from api.pagination import DefaultPagination
from patient.models import Patient
from patient.serializers import PatientSerializer
from patient.services import PatientService

# Create your views here.


class PatientViewSet(ModelViewSet):
    serializer_class = PatientSerializer
    pagination_class = DefaultPagination
    filter_backends = [SearchFilter]
    search_fields = ['full_name', 'phone']

    def get_permissions(self):
        if self.request.method == 'DELETE':
            return [IsAdminUser()]
        return [IsAuthenticated()]

    def get_queryset(self):
        if getattr(self, 'swagger_fake_view', False):
            return Patient.objects.none()
        queryset = Patient.objects.select_related('user')
        if self.request.user.is_staff:
            return queryset
        return queryset.filter(user=self.request.user)

    def perform_create(self, serializer):
        serializer.instance = PatientService.register(self.request.user, **serializer.validated_data)

    def perform_update(self, serializer):
        serializer.instance = PatientService.update(serializer.instance, **serializer.validated_data)
