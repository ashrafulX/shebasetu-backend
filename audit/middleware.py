import uuid
from contextvars import ContextVar

request_context = ContextVar('request_context', default={'request_id': '-', 'ip': None})


def get_client_ip(request):
    forwarded = request.META.get('HTTP_X_FORWARDED_FOR', '')
    if forwarded:
        return forwarded.split(',')[0].strip()
    return request.META.get('REMOTE_ADDR') or None


class RequestContextMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request_id = uuid.uuid4().hex[:12]
        token = request_context.set({'request_id': request_id, 'ip': get_client_ip(request)})
        try:
            response = self.get_response(request)
        finally:
            request_context.reset(token)
        response['X-Request-ID'] = request_id
        return response
