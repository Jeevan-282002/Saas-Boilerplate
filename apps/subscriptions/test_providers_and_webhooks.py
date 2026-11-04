import json
import uuid
from datetime import UTC, datetime

from django.test import TestCase
from rest_framework.test import APIClient

from apps.subscriptions.models import Plan, Subscription, WebhookEvent
from apps.subscriptions.providers import get_payment_provider
from apps.tenants.models import Tenant


class PaymentProviderAndWebhookTests(TestCase):
    def setUp(self):
        self.tenant = Tenant.objects.create(
            name="Billing Org",
            slug="billing-org",
            domain="billing.localhost",
            database_alias="tenant_" + uuid.uuid4().hex,
        )
        self.plan = Plan.objects.get(code="pro")
        self.sub_ref = "sub_mock_" + uuid.uuid4().hex
        self.subscription = Subscription.objects.create(
            tenant=self.tenant,
            plan=self.plan,
            status=Subscription.Status.ACTIVE,
            starts_at=datetime(2026, 1, 1, tzinfo=UTC),
            current_period_start=datetime(2026, 1, 1, tzinfo=UTC),
            current_period_end=datetime(2026, 2, 1, tzinfo=UTC),
            provider="mock",
            provider_subscription_id=self.sub_ref,
        )
        self.client = APIClient()

    def test_mock_provider_checkout_and_cancellation(self):
        provider = get_payment_provider("mock")
        url = provider.create_checkout_session(
            subscription_reference=self.sub_ref,
            return_url="https://app.example.com/return",
        )
        self.assertIn(self.sub_ref, url)

        provider.cancel_subscription(subscription_reference=self.sub_ref)
        self.assertIn(self.sub_ref, provider.canceled_subscriptions)

    def test_webhook_invalid_signature_rejected(self):
        payload = json.dumps({"test": "data"}).encode("utf-8")
        response = self.client.post(
            "/api/subscriptions/webhooks/mock/",
            data=payload,
            content_type="application/json",
            HTTP_X_SIGNATURE="invalid_signature",
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"], "Invalid webhook signature.")

    def test_webhook_valid_event_updates_subscription_and_is_idempotent(self):
        event_id = "evt_" + uuid.uuid4().hex
        event_payload = {
            "event_id": event_id,
            "subscription_reference": self.sub_ref,
            "status": "active",
            "period_start": "2026-02-01T00:00:00Z",
            "period_end": "2026-03-01T00:00:00Z",
            "event_type": "invoice.payment_succeeded",
        }
        body = json.dumps(event_payload).encode("utf-8")

        # 1. First delivery
        response = self.client.post(
            "/api/subscriptions/webhooks/mock/",
            data=body,
            content_type="application/json",
            HTTP_X_SIGNATURE="sig_mock_secret",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "success")

        # Verify subscription was updated
        self.subscription.refresh_from_db()
        self.assertEqual(
            self.subscription.current_period_end,
            datetime(2026, 3, 1, 0, 0, tzinfo=UTC),
        )

        # Verify WebhookEvent recorded as PROCESSED
        record = WebhookEvent.objects.get(provider="mock", event_id=event_id)
        self.assertEqual(record.status, WebhookEvent.Status.PROCESSED)
        self.assertIsNotNone(record.processed_at)

        # 2. Second delivery (idempotency check)
        response_dup = self.client.post(
            "/api/subscriptions/webhooks/mock/",
            data=body,
            content_type="application/json",
            HTTP_X_SIGNATURE="sig_mock_secret",
        )
        self.assertEqual(response_dup.status_code, 200)
        self.assertIn("idempotent duplicate", response_dup.json()["detail"])

        # Confirm count remains exactly 1
        self.assertEqual(
            WebhookEvent.objects.filter(provider="mock", event_id=event_id).count(),
            1,
        )
