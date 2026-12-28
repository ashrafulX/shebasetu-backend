from django.contrib.auth import get_user_model
from rest_framework import status
from rest_framework.exceptions import APIException
from rest_framework.settings import api_settings
from rest_framework.throttling import ScopedRateThrottle
from rest_framework_simplejwt.exceptions import TokenError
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
        try:
            response = super().post(request, *args, **kwargs)
        except APIException:
            if user:
                AuditService.record(None, 'auth.login_failed', user, reason='Invalid credentials')
            raise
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
