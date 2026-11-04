import re
import uuid

from django.http import HttpRequest, HttpResponse

from apps.common.tracing import clear_correlation_id, set_correlation_id

REQUEST_ID_REGEX = re.compile(r"^[a-zA-Z0-9_-]{8,64}$")


class RequestCorrelationMiddleware:
    """Extract or generate a unique X-Request-ID for every incoming HTTP request

    and ensure it is returned in the HTTP response headers.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        incoming_id = request.headers.get("X-Request-ID", "").strip()
        if incoming_id and REQUEST_ID_REGEX.match(incoming_id):
            correlation_id = incoming_id
        else:
            correlation_id = uuid.uuid4().hex

        request.correlation_id = correlation_id
        request.request_id = correlation_id

        token = set_correlation_id(correlation_id)
        try:
            response = self.get_response(request)
        finally:
            clear_correlation_id(token)

        response["X-Request-ID"] = correlation_id
        return response


class SecurityHeadersMiddleware:
    """Enforce commercial-grade security headers including Content-Security-Policy."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        response = self.get_response(request)

        # Content-Security-Policy
        if "Content-Security-Policy" not in response:
            csp = (
                "default-src 'self'; "
                "script-src 'self' 'unsafe-inline' 'unsafe-eval' "
                "https://cdn.jsdelivr.net https://cdn.tailwindcss.com; "
                "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net "
                "https://cdnjs.cloudflare.com https://fonts.googleapis.com; "
                "font-src 'self' https://fonts.gstatic.com https://cdnjs.cloudflare.com data:; "
                "img-src 'self' data: https:; "
                "connect-src 'self' https://cdn.tailwindcss.com; "
                "frame-ancestors 'none';"
            )
            response["Content-Security-Policy"] = csp

        # Permissions-Policy
        if "Permissions-Policy" not in response:
            response["Permissions-Policy"] = (
                "camera=(), microphone=(), geolocation=(), payment=()"
            )

        return response
