import logging

from apps.common.tracing import get_correlation_id
from apps.tenants.context import get_tenant_alias


class ContextFilter(logging.Filter):
    """Inject correlation ID and tenant alias into log records for structured JSON logging."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = get_correlation_id() or "-"
        record.tenant = get_tenant_alias() or "-"
        return True
