from rest_framework import permissions


class LeavePermission(permissions.BasePermission):
    def has_permission(self, request, view):
        user = request.user
        if not (user and user.is_authenticated):
            return False
        if user.is_superuser or user.role == 'ADMIN':
            return True
        if request.method in permissions.SAFE_METHODS:
            return user.role in ('DOCTOR', 'STAFF')
        return user.role == 'DOCTOR'
