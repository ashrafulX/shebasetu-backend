from django.contrib.auth import get_user_model
from django.contrib.auth.signals import user_logged_in, user_logged_out, user_login_failed
from django.dispatch import receiver

from audit.services import AuditService


@receiver(user_logged_in)
def log_session_login(sender, request, user, **kwargs):
    AuditService.record(user, 'auth.login', user)


@receiver(user_logged_out)
def log_session_logout(sender, request, user, **kwargs):
    if user and getattr(user, 'is_authenticated', False):
        AuditService.record(user, 'auth.logout', user)


@receiver(user_login_failed)
def log_session_login_failed(sender, credentials, request, **kwargs):
    email = str(credentials.get('email') or credentials.get('username') or '').strip().lower()
    if not email:
        return
    user = get_user_model().objects.filter(email__iexact=email).first()
    if user:
        AuditService.record(None, 'auth.login_failed', user, reason='Invalid credentials')
    else:
        AuditService.record(
            None,
            'auth.login_failed',
            object_type='user',
            object_id='0',
            object_label=email,
            reason='Unknown account',
        )
