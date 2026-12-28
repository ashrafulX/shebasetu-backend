from rest_framework import permissions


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


class RolePermission(permissions.BasePermission):
    def has_permission(self, request, view):
        user = request.user
        if not (user and user.is_authenticated):
            return False
        if user.is_superuser:
            return True
        action = getattr(view, 'action', None)
        if action is None or action == 'metadata':
            return True
        roles = view.action_roles.get(action, view.action_roles.get('default', ()))
        return getattr(user, 'role', None) in roles


def is_schema_view(view):
    return getattr(view, 'swagger_fake_view', False)
