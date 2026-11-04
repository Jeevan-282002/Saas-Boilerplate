import logging
import uuid
from unittest.mock import MagicMock

from django.test import RequestFactory, SimpleTestCase, TestCase
from rest_framework.test import APIClient

from apps.common.logging import ContextFilter
from apps.common.middleware import RequestCorrelationMiddleware
from apps.common.tracing import clear_correlation_id, set_correlation_id
from apps.tenants.context import tenant_context


class RequestCorrelationMiddlewareTests(SimpleTestCase):
    def setUp(self):
        self.factory = RequestFactory()

    def test_generates_request_id_when_missing(self):
        request = self.factory.get("/")
        response = MagicMock()
        response.__setitem__ = MagicMock()

        handler = RequestCorrelationMiddleware(lambda req: response)
        handler(request)

        self.assertTrue(hasattr(request, "correlation_id"))
        self.assertEqual(len(request.correlation_id), 32)
        response.__setitem__.assert_called_with("X-Request-ID", request.correlation_id)

    def test_preserves_valid_incoming_request_id(self):
        custom_id = "req_custom_12345678"
        request = self.factory.get("/", HTTP_X_REQUEST_ID=custom_id)
        response = MagicMock()
        response.__setitem__ = MagicMock()

        handler = RequestCorrelationMiddleware(lambda req: response)
        handler(request)

        self.assertEqual(request.correlation_id, custom_id)
        response.__setitem__.assert_called_with("X-Request-ID", custom_id)

    def test_sanitizes_invalid_incoming_request_id(self):
        malformed_id = "bad id with spaces and <script>"
        request = self.factory.get("/", HTTP_X_REQUEST_ID=malformed_id)
        response = MagicMock()
        response.__setitem__ = MagicMock()

        handler = RequestCorrelationMiddleware(lambda req: response)
        handler(request)

        self.assertNotEqual(request.correlation_id, malformed_id)
        self.assertEqual(len(request.correlation_id), 32)


class SecurityHeadersMiddlewareTests(TestCase):
    def test_security_headers_present_on_api_responses(self):
        client = APIClient()
        response = client.get("/api/health/")
        self.assertEqual(response.status_code, 200)

        # X-Request-ID
        self.assertIn("X-Request-ID", response.headers)

        # Content-Security-Policy
        self.assertIn("Content-Security-Policy", response.headers)
        self.assertIn("default-src 'self'", response.headers["Content-Security-Policy"])

        # Permissions-Policy
        self.assertIn("Permissions-Policy", response.headers)
        self.assertIn("camera=()", response.headers["Permissions-Policy"])


class StructuredLoggingFilterTests(SimpleTestCase):
    def test_context_filter_injects_correlation_and_tenant(self):
        filter_ = ContextFilter()
        record = logging.LogRecord(
            name="test_logger",
            level=logging.INFO,
            pathname="test.py",
            lineno=1,
            msg="test event",
            args=(),
            exc_info=None,
        )

        test_corr_id = "corr_" + uuid.uuid4().hex
        token = set_correlation_id(test_corr_id)
        try:
            with tenant_context("tenant_abc123"):
                filter_.filter(record)
                self.assertEqual(record.request_id, test_corr_id)
                self.assertEqual(record.tenant, "tenant_abc123")
        finally:
            clear_correlation_id(token)
