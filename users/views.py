from django.contrib.auth import get_user_model
from django.db import transaction
from djoser.views import UserViewSet
from rest_framework import status
from rest_framework.settings import api_settings
from rest_framework.throttling import ScopedRateThrottle
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken, OutstandingToken
from rest_framework_simplejwt.tokens import RefreshToken
from rest_framework_simplejwt.views import TokenBlacklistView, TokenObtainPairView

from audit.services import AuditService

# Create your views here.


class LoginRateThrottle(ScopedRateThrottle):
    scope = 'login'

    def get_rate(self):
        return api_settings.DEFAULT_THROTTLE_RATES.get(self.scope)


class LoginView(TokenObtainPairView):
    throttle_classes = [LoginRateThrottle]
    throttle_scope = 'login'

    def post(self, request, *args, **kwargs):
        email = str(request.data.get('email', '')).strip().lower()
        user = get_user_model().objects.filter(email__iexact=email).first() if email else None
        # Failed attempts are recorded by the user_login_failed signal in audit.signals.
        response = super().post(request, *args, **kwargs)
        if response.status_code == status.HTTP_200_OK and user:
            AuditService.record(user, 'auth.login', user)
        return response


class LogoutView(TokenBlacklistView):
    def post(self, request, *args, **kwargs):
        actor = request.user if request.user.is_authenticated else None
        if actor is None:
            raw = request.data.get('refresh')
            if raw:
                try:
                    token = RefreshToken(raw)
                    actor = get_user_model().objects.filter(pk=token.get('user_id')).first()
                except TokenError:
                    actor = None
        response = super().post(request, *args, **kwargs)
        if response.status_code == status.HTTP_200_OK and actor:
            AuditService.record(actor, 'auth.logout', actor)
        return response


class AccountViewSet(UserViewSet):
    @staticmethod
    def _end_sessions(user):
        """Access tokens die through CHECK_REVOKE_TOKEN; refresh tokens are blacklisted here."""
        BlacklistedToken.objects.bulk_create(
            [
                BlacklistedToken(token=token)
                for token in OutstandingToken.objects.filter(user=user, blacklistedtoken__isnull=True)
            ],
            ignore_conflicts=True,
        )
        AuditService.record(user, 'auth.password_changed', user)

    def set_password(self, request, *args, **kwargs):
        with transaction.atomic():
            response = super().set_password(request, *args, **kwargs)
            self._end_sessions(request.user)
        return response
