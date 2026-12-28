from django.contrib.auth import get_user_model
from rest_framework import status
from rest_framework.exceptions import APIException
from rest_framework_simplejwt.views import TokenObtainPairView

from audit.services import AuditService

# Create your views here.


class LoginView(TokenObtainPairView):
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
