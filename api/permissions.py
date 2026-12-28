from rest_framework import permissions


class BaseRolePermission(permissions.BasePermission):
    allowed_roles = ()

    def has_permission(self, request, view):
        user = request.user
        if not (user and user.is_authenticated):
            return False
        if user.is_superuser:
            return True
        return getattr(user, 'role', None) in self.allowed_roles


class IsAdmin(BaseRolePermission):
    allowed_roles = ('ADMIN',)


class IsSuperuser(permissions.BasePermission):
    def has_permission(self, request, view):
        user = request.user
        return bool(user and user.is_authenticated and user.is_superuser)


class IsDoctor(BaseRolePermission):
    allowed_roles = ('DOCTOR', 'ADMIN')


class IsStaff(BaseRolePermission):
    allowed_roles = ('STAFF', 'ADMIN')


class IsPatient(BaseRolePermission):
    allowed_roles = ('PATIENT', 'ADMIN')


class IsPatientOrStaff(BaseRolePermission):
    allowed_roles = ('PATIENT', 'STAFF', 'ADMIN')


class IsDoctorOrStaff(BaseRolePermission):
    allowed_roles = ('DOCTOR', 'STAFF', 'ADMIN')


class IsLabTech(BaseRolePermission):
    allowed_roles = ('LAB_TECH', 'ADMIN')


class IsPathologist(BaseRolePermission):
    allowed_roles = ('PATHOLOGIST', 'ADMIN')


class IsLabPersonnel(BaseRolePermission):
    allowed_roles = ('LAB_TECH', 'PATHOLOGIST', 'STAFF', 'ADMIN')


class IsFinance(BaseRolePermission):
    allowed_roles = ('ACCOUNTANT', 'ADMIN')


class IsFinanceOrStaff(BaseRolePermission):
    allowed_roles = ('STAFF', 'ACCOUNTANT', 'ADMIN')


class IsAdminOrReadOnly(permissions.BasePermission):
    def has_permission(self, request, view):
        if request.method in permissions.SAFE_METHODS:
            return True
        user = request.user
        return bool(
            user
            and user.is_authenticated
            and (user.is_superuser or user.is_staff or getattr(user, 'role', None) == 'ADMIN')
        )


class FullDjangoModelPermission(permissions.DjangoModelPermissions):
    def __init__(self):
        self.perms_map['GET'] = ['%(app_label)s.view_%(model_name)s']


def is_schema_view(view):
    return getattr(view, 'swagger_fake_view', False)
