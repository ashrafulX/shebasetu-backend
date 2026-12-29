from django.db.models import Q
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
            and (user.is_superuser or getattr(user, 'role', None) == 'ADMIN')
        )


BRANCH_ROLES = ('STAFF', 'LAB_TECH', 'PATHOLOGIST', 'ACCOUNTANT')


def branch_limit(user):
    """The only branch this employee may work in, or None when not limited to one."""
    if user.is_superuser or user.role not in BRANCH_ROLES:
        return None
    return user.branch_id


def can_use_branch(user, branch_id):
    limit = branch_limit(user)
    return limit is None or branch_id is None or branch_id == limit


def limit_to_branch(queryset, user, field='branch'):
    """Same rule as can_use_branch: own branch plus records not assigned to any branch."""
    limit = branch_limit(user)
    if limit is None:
        return queryset
    return queryset.filter(Q(**{field: limit}) | Q(**{f'{field}__isnull': True}))


def is_front_desk(user):
    """Desk staff run bookings and hand over reports; they do not read clinical notes."""
    return not user.is_superuser and user.role == 'STAFF'


def is_schema_view(view):
    return getattr(view, 'swagger_fake_view', False)
