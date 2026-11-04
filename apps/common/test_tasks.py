import uuid

from celery import shared_task
from django.db import connections
from django.test import TestCase

from apps.common.models import OutboxEvent
from apps.common.tasks import TenantAwareTask, dispatch_outbox_events, emit_outbox_event
from apps.common.tracing import get_correlation_id
from apps.tenants.context import get_tenant_alias
from apps.tenants.models import Tenant


@shared_task(base=TenantAwareTask)
def sample_tenant_task():
    return {
        "tenant_alias": get_tenant_alias(),
        "correlation_id": get_correlation_id(),
    }


class TenantAwareTaskTests(TestCase):
    databases = "__all__"

    def setUp(self):
        self._initial_db_aliases = set(connections.databases.keys())

    def tearDown(self):
        for alias in set(connections.databases.keys()) - self._initial_db_aliases:
            if alias in connections:
                connections[alias].close()
            connections.databases.pop(alias, None)

    def test_tenant_aware_task_context_propagation(self):
        alias = "tenant_" + uuid.uuid4().hex
        corr_id = "corr_" + uuid.uuid4().hex

        # Run synchronously
        result = sample_tenant_task(
            _tenant_alias=alias,
            _correlation_id=corr_id,
        )

        self.assertEqual(result["tenant_alias"], alias)
        self.assertEqual(result["correlation_id"], corr_id)

        # Ensure context was reset in calling environment
        self.assertIsNone(get_tenant_alias())
        self.assertIsNone(get_correlation_id())

    def test_outbox_event_creation_and_dispatch(self):
        tenant = Tenant.objects.create(
            name="Outbox Org",
            slug="outbox-org",
            domain="outbox.localhost",
            database_alias="tenant_" + uuid.uuid4().hex,
        )

        event = emit_outbox_event(
            event_name="user.signup",
            payload={"email": "newuser@example.com"},
            tenant=tenant,
            correlation_id="corr_test_123",
        )

        self.assertEqual(event.status, OutboxEvent.Status.PENDING)
        self.assertEqual(event.correlation_id, "corr_test_123")

        # Dispatch
        dispatched_count = dispatch_outbox_events()
        self.assertGreaterEqual(dispatched_count, 1)

        event.refresh_from_db()
        self.assertEqual(event.status, OutboxEvent.Status.DISPATCHED)
        self.assertIsNotNone(event.dispatched_at)
