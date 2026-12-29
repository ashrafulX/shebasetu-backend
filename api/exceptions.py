import logging

from django.db import DatabaseError, IntegrityError, OperationalError
from django.db.models import ProtectedError
from rest_framework import status
from rest_framework.exceptions import APIException, ValidationError
from rest_framework.response import Response
from rest_framework.views import exception_handler

logger = logging.getLogger(__name__)


class BusinessRuleError(APIException):
    status_code = status.HTTP_400_BAD_REQUEST
    default_code = 'not_allowed'

    def __init__(self, detail, code=None, **extra):
        super().__init__(detail, code or self.default_code)
        self.extra = extra


class ConflictError(BusinessRuleError):
    status_code = status.HTTP_409_CONFLICT
    default_code = 'conflict'


def _first_message(data):
    if isinstance(data, dict):
        key, value = next(iter(data.items()), ('', 'Invalid input.'))
        message = _first_message(value)
        return message if key in ('non_field_errors', 'detail') else f'{key}: {message}'
    if isinstance(data, list):
        return _first_message(data[0]) if data else 'Invalid input.'
    return str(data)


def api_exception_handler(exc, context):
    if isinstance(exc, ProtectedError):
        exc = ConflictError('Other records depend on this one, so it cannot be deleted.', code='in_use')
    elif isinstance(exc, IntegrityError):
        logger.warning('Integrity error: %s', exc)
        exc = ConflictError('A conflicting record already exists. Please refresh and try again.')
    elif isinstance(exc, (OperationalError, DatabaseError)):
        logger.error('Database error: %s', exc)
        return Response(
            {'detail': 'Database error occurred. Nothing was saved.', 'code': 'database_error'},
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )

    response = exception_handler(exc, context)
    if response is None:
        return None

    if isinstance(exc, ValidationError):
        response.data = {
            'detail': _first_message(response.data),
            'code': 'invalid',
            'errors': response.data,
        }
    elif isinstance(exc, APIException):
        codes = exc.get_codes()
        body = {
            'detail': _first_message(response.data),
            'code': codes if isinstance(codes, str) else getattr(exc, 'default_code', 'error'),
        }
        if isinstance(codes, dict) and isinstance(codes.get('code'), str):
            body['code'] = str(exc.detail.get('code'))
        body.update(getattr(exc, 'extra', {}))
        response.data = body

    return response
