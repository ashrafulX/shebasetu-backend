from django.conf import settings
from django.db import connection
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from drf_yasg.utils import swagger_auto_schema
from rest_framework import status
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from api.jobs import run_all_jobs


@swagger_auto_schema(method='get', responses={200: 'Service healthy', 503: 'Database unavailable'})
@api_view(['GET'])
@authentication_classes([])
@permission_classes([AllowAny])
def health(request):
    try:
        with connection.cursor() as cursor:
            cursor.execute('SELECT 1')
            cursor.fetchone()
    except Exception:
        return Response(
            {'status': 'error', 'database': 'unavailable', 'timestamp': timezone.now().isoformat()},
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )
    return Response(
        {'status': 'ok', 'database': 'ok', 'timestamp': timezone.now().isoformat()},
        status=status.HTTP_200_OK,
    )


@swagger_auto_schema(method='post', request_body=None, responses={200: 'Scheduled jobs executed'})
@api_view(['POST'])
@permission_classes([AllowAny])
def cron(request):
    authorized = bool(request.user and request.user.is_authenticated and request.user.is_superuser)
    if not authorized and settings.CRON_SECRET:
        expected = f'Bearer {settings.CRON_SECRET}'
        authorized = constant_time_compare(request.headers.get('Authorization', ''), expected)
    if not authorized:
        return Response(
            {'detail': 'Not authorized to trigger scheduled jobs.', 'code': 'forbidden'},
            status=status.HTTP_403_FORBIDDEN,
        )
    return Response(run_all_jobs(), status=status.HTTP_200_OK)
