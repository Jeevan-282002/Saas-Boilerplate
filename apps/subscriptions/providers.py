import hashlib
import json
import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from django.db import transaction
from django.utils import timezone as django_timezone
from rest_framework.exceptions import PermissionDenied

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class VerifiedSubscriptionEvent:
    event_id: str
    subscription_reference: str
    status: str
    period_start: datetime
    period_end: datetime
    event_type: str = "subscription.updated"
    raw_payload: dict | None = None


class PaymentProvider(Protocol):
    def create_checkout_session(self, *, subscription_reference: str, return_url: str) -> str:
        """Create a provider checkout session; this never marks a subscription paid."""
        ...

    def verify_webhook(self, *, payload: bytes, signature: str) -> VerifiedSubscriptionEvent:
        """Return an event only after validating provider authenticity and payment state."""
        ...

    def cancel_subscription(self, *, subscription_reference: str) -> None:
        """Request cancellation from the provider."""
        ...


class PaymentProviderBase(ABC):
    """Abstract base class for payment provider implementations."""

    @abstractmethod
    def create_checkout_session(self, *, subscription_reference: str, return_url: str) -> str:
        pass

    @abstractmethod
    def verify_webhook(self, *, payload: bytes, signature: str) -> VerifiedSubscriptionEvent:
        pass

    @abstractmethod
    def cancel_subscription(self, *, subscription_reference: str) -> None:
        pass


class MockPaymentProvider(PaymentProviderBase):
    """In-memory mock payment provider for local development, testing, and CI."""

    def __init__(self, webhook_secret: str = "mock_secret") -> None:
        self.webhook_secret = webhook_secret
        self.canceled_subscriptions: list[str] = []

    def create_checkout_session(self, *, subscription_reference: str, return_url: str) -> str:
        return (
            f"https://mock-billing.example.com/checkout/{subscription_reference}"
            f"?return={return_url}"
        )

    def cancel_subscription(self, *, subscription_reference: str) -> None:
        self.canceled_subscriptions.append(subscription_reference)

    def verify_webhook(self, *, payload: bytes, signature: str) -> VerifiedSubscriptionEvent:
        if signature != f"sig_{self.webhook_secret}":
            raise PermissionDenied("Invalid webhook signature.")
        try:
            data = json.loads(payload.decode("utf-8"))
        except Exception as exc:
            raise PermissionDenied("Invalid JSON payload.") from exc

        return VerifiedSubscriptionEvent(
            event_id=data["event_id"],
            subscription_reference=data["subscription_reference"],
            status=data["status"],
            period_start=datetime.fromisoformat(data["period_start"]),
            period_end=datetime.fromisoformat(data["period_end"]),
            event_type=data.get("event_type", "subscription.updated"),
            raw_payload=data,
        )


_PROVIDERS: dict[str, PaymentProvider] = {
    "mock": MockPaymentProvider(),
}


def get_payment_provider(name: str = "mock") -> PaymentProvider:
    if name not in _PROVIDERS:
        raise ValueError(f"Unsupported payment provider: {name!r}")
    return _PROVIDERS[name]


def register_payment_provider(name: str, provider: PaymentProvider) -> None:
    _PROVIDERS[name] = provider


def process_webhook_idempotently(
    *,
    provider_name: str,
    payload: bytes,
    signature: str,
) -> tuple[bool, str]:
    """Verify and process a payment webhook idempotently.

    Returns (is_processed, message).
    """
    from apps.subscriptions.models import Subscription, WebhookEvent
    from apps.subscriptions.services import apply_verified_provider_event

    provider = get_payment_provider(provider_name)
    event = provider.verify_webhook(payload=payload, signature=signature)

    payload_hash = hashlib.sha256(payload).hexdigest()

    with transaction.atomic(using="default"):
        webhook_record, created = (
            WebhookEvent.objects.using("default")
            .select_for_update()
            .get_or_create(
                provider=provider_name,
                event_id=event.event_id,
                defaults={
                    "event_type": event.event_type,
                    "payload_hash": payload_hash,
                    "status": WebhookEvent.Status.PENDING,
                    "payload": event.raw_payload or {},
                },
            )
        )

        if not created and webhook_record.status == WebhookEvent.Status.PROCESSED:
            return True, "Event already processed (idempotent duplicate)."

        try:
            subscription = Subscription.objects.using("default").get(
                provider_subscription_id=event.subscription_reference,
            )
            apply_verified_provider_event(subscription, event)
            webhook_record.status = WebhookEvent.Status.PROCESSED
            webhook_record.processed_at = django_timezone.now()
            webhook_record.save(using="default", update_fields=["status", "processed_at"])
            return True, "Subscription updated successfully."
        except Subscription.DoesNotExist:
            webhook_record.status = WebhookEvent.Status.IGNORED
            webhook_record.error_message = (
                f"No subscription found with ref {event.subscription_reference}"
            )
            webhook_record.save(using="default", update_fields=["status", "error_message"])
            return False, webhook_record.error_message
        except Exception as exc:
            webhook_record.status = WebhookEvent.Status.FAILED
            webhook_record.error_message = str(exc)
            webhook_record.save(using="default", update_fields=["status", "error_message"])
            raise
