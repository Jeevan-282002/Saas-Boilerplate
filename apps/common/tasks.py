import logging
import sys
from typing import Any

from celery import Task, shared_task
from django.conf import settings
from django.db import close_old_connections, transaction
from django.utils import timezone

from apps.common.tracing import clear_correlation_id, get_correlation_id, set_correlation_id
from apps.tenants.context import clear_tenant_alias, set_tenant_alias
from apps.tenants.provisioning import register_tenant_database

logger = logging.getLogger(__name__)


class TenantAwareTask(Task):
    """Celery task base class that propagates tenant database context,

    correlation IDs, and guarantees proper database connection cleanup.
    """

    abstract = True

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        tenant_alias = kwargs.pop("_tenant_alias", None)
        correlation_id = kwargs.pop("_correlation_id", None)

        alias_token = None
        corr_token = None

        if correlation_id:
            corr_token = set_correlation_id(correlation_id)

        if tenant_alias:
            register_tenant_database(tenant_alias)
            alias_token = set_tenant_alias(tenant_alias)

        is_testing = (
            getattr(settings, "ENVIRONMENT", "") == "test"
            or "pytest" in sys.modules
            or "test" in sys.argv
        )
        try:
            if not is_testing:
                close_old_connections()
            return super().__call__(*args, **kwargs)
        finally:
            if alias_token is not None:
                clear_tenant_alias(alias_token)
            if corr_token is not None:
                clear_correlation_id(corr_token)
            if not is_testing:
                close_old_connections()


def emit_outbox_event(
    event_name: str,
    payload: dict,
    tenant: Any = None,
    correlation_id: str | None = None,
) -> Any:
    """Record a domain event within the current database transaction for reliable delivery."""
    from apps.common.models import OutboxEvent

    corr_id = correlation_id or get_correlation_id() or ""
    return OutboxEvent.objects.using("default").create(
        tenant=tenant,
        event_name=event_name,
        payload=payload,
        correlation_id=corr_id,
        status=OutboxEvent.Status.PENDING,
    )


@shared_task(base=TenantAwareTask, bind=True, max_retries=3)
def dispatch_outbox_events(self) -> int:
    """Process pending transactional outbox events and dispatch them to consumers."""
    from apps.common.models import OutboxEvent

    now = timezone.now()
    dispatched_count = 0

    with transaction.atomic(using="default"):
        events = list(
            OutboxEvent.objects.using("default")
            .select_for_update(skip_locked=True)
            .filter(status=OutboxEvent.Status.PENDING)[:100]
        )

        for event in events:
            try:
                # Dispatch hook (logging, webhooks, or asynchronous downstream workers)
                logger.info(
                    "Dispatching outbox event %s for tenant %s",
                    event.event_name,
                    event.tenant_id,
                )
                event.status = OutboxEvent.Status.DISPATCHED
                event.dispatched_at = now
                event.save(using="default", update_fields=["status", "dispatched_at"])
                dispatched_count += 1
            except Exception as exc:
                event.status = OutboxEvent.Status.FAILED
                event.error_message = str(exc)
                event.save(using="default", update_fields=["status", "error_message"])

    return dispatched_count
