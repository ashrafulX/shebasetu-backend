import ipaddress
import uuid
from contextvars import ContextVar

from rest_framework.settings import api_settings

request_context = ContextVar('request_context', default={'request_id': '-', 'ip': None})


def get_client_ip(request):
    # Same rule as DRF throttling: X-Forwarded-For is client-controlled, so only
    # the entries added by our own NUM_PROXIES proxies are trusted.
    proxies = api_settings.NUM_PROXIES
    forwarded = request.META.get('HTTP_X_FORWARDED_FOR', '')
    address = request.META.get('REMOTE_ADDR', '')
    if proxies and forwarded:
        hops = forwarded.split(',')
        address = hops[-min(proxies, len(hops))].strip()
    try:
        return str(ipaddress.ip_address(address))
    except ValueError:
        return None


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
