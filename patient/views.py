from rest_framework.filters import SearchFilter
from rest_framework.viewsets import ModelViewSet

from api.pagination import DefaultPagination
from api.permissions import RolePermission, is_schema_view
from patient.models import Patient
from patient.serializers import PatientSerializer
from patient.services import PatientService
from users.models import User

# Create your views here.


class PatientViewSet(ModelViewSet):
    serializer_class = PatientSerializer
    permission_classes = [RolePermission]
    action_roles = {
        'list': (User.PATIENT, User.DOCTOR, User.STAFF, User.ADMIN),
        'retrieve': (User.PATIENT, User.DOCTOR, User.STAFF, User.ADMIN),
        'create': (User.PATIENT, User.STAFF, User.ADMIN),
        'update': (User.PATIENT, User.STAFF, User.ADMIN),
        'partial_update': (User.PATIENT, User.STAFF, User.ADMIN),
        'destroy': (User.ADMIN,),
    }
    pagination_class = DefaultPagination
    filter_backends = [SearchFilter]
    search_fields = ['full_name', 'phone']

    def get_queryset(self):
        if is_schema_view(self):
            return Patient.objects.none()
        queryset = Patient.objects.select_related('user')
        user = self.request.user
        if user.is_superuser or user.role in (User.STAFF, User.ADMIN):
            return queryset
        if user.role == User.DOCTOR:
            return queryset.filter(appointments__doctor__user=user).distinct()
        return queryset.filter(user=user)

    def perform_create(self, serializer):
        serializer.instance = PatientService.register(self.request.user, **serializer.validated_data)

    def perform_update(self, serializer):
        serializer.instance = PatientService.update(serializer.instance, **serializer.validated_data)
