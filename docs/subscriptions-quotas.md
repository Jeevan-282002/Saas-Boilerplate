# Subscriptions, Billing & Universal Quota Engine

The foundation provides a commercial-grade billing and quota architecture that is **completely product-independent**. The core subscription module does not contain any hardcoded knowledge of projects, tasks, contacts, or external products.

---

## 1. Subscription Lifecycle & State Machine

Tenant subscriptions progress through clear status states:

```mermaid
stateDiagram-v2
    [*] --> TRIALING: Org Created (14-Day Pro Trial)
    TRIALING --> ACTIVE: Customer Enters Payment / Checkout
    TRIALING --> EXPIRED: Trial Period Ends Without Payment

    ACTIVE --> PAST_DUE: Failed Invoice Payment
    PAST_DUE --> ACTIVE: Payment Method Fixed
    PAST_DUE --> CANCELED: Payment Retries Exhausted

    ACTIVE --> CANCELED: Immediate Cancellation
    ACTIVE --> ACTIVE: cancel_at_period_end=True (Scheduled)
    ACTIVE --> CANCELED: Period Ends on Scheduled Cancel
```

### Entitlement Rule:
A tenant is entitled to read and write business resources **only** when `subscription.status` is `ACTIVE` or `TRIALING` and current period timestamps are valid. Expired or canceled organizations receive immediate `403 Forbidden` on mutation requests.

---

## 2. Universal Quota Engine (`QuotaRegistry`)

Rather than hardcoding resource counts inside billing services, the foundation implements a **dynamic Quota Registry** (`apps/subscriptions/quota.py`):

```python
from apps.subscriptions.quota import quota_registry

# Any application can register a quota-tracked resource:
quota_registry.register(
    name="projects",
    counter=lambda sub, db: Project.objects.using(db).count(),
    limit_key="projects",
    display_name="Projects",
)
```

### Usage Checking & Enforcement:
```python
# Check without raising (returns bool):
can_create = quota_registry.check_quota(subscription, "projects", increment=1, tenant_database=db)

# Enforce (raises PermissionDenied if quota is exceeded):
quota_registry.enforce(subscription, "projects", increment=1, tenant_database=db)
```

### Aggregated Usage Reporting (`/api/subscription/usage/`):
When a tenant queries its usage endpoint, `QuotaRegistry.get_all_usage()` queries every registered resource dynamically:

```json
{
  "users": {
    "used": 4,
    "limit": 10,
    "remaining": 6
  },
  "projects": {
    "used": 15,
    "limit": 50,
    "remaining": 35
  },
  "contacts": {
    "used": 128,
    "limit": 500,
    "remaining": 372
  }
}
```

---

## 3. Provider-Independent Payment Abstraction

The foundation defines a standard interface (`PaymentProviderBase`) for all payment operations, eliminating vendor lock-in to Stripe, LemonSqueezy, or Paddle:

```mermaid
classDiagram
    class PaymentProviderBase {
        <<abstract>>
        +create_checkout_session(subscription_reference, return_url)* str
        +verify_webhook(payload, signature)* VerifiedSubscriptionEvent
        +cancel_subscription(subscription_reference)* None
    }

    class MockPaymentProvider {
        +webhook_secret: str
        +create_checkout_session()
        +verify_webhook()
        +cancel_subscription()
    }

    class StripePaymentProvider {
        <<planned>>
        +api_key: str
        +webhook_secret: str
        +create_checkout_session()
        +verify_webhook()
        +cancel_subscription()
    }

    PaymentProviderBase <|-- MockPaymentProvider
    PaymentProviderBase <|-- StripePaymentProvider
```

### Mock Provider for CI & Local Development (Implemented & Tested):
The built-in `MockPaymentProvider` in `apps/subscriptions/providers.py` allows full end-to-end billing and webhook testing without external API credentials or internet connectivity.

### Live Gateway Providers (Planned):
Live third-party providers (such as Stripe, LemonSqueezy, or Paddle) follow the `PaymentProviderBase` contract and plug in via `get_payment_provider("<name>")`.

---

## 4. Idempotent Webhook Processing Architecture

External payment webhooks often retry upon network timeouts. Without idempotency, duplicate events can cause double-billing, incorrect period extensions, or audit pollution.

The platform guarantees **strictly once processing** via the `WebhookEvent` model:

```mermaid
flowchart TD
    Webhook[Incoming Webhook POST /api/subscriptions/webhooks/provider/] --> CalcHash[Calculate SHA-256 of Payload]
    CalcHash --> GetOrCreate[get_or_create WebhookEvent in Atomic Lock]

    GetOrCreate --> CheckCreated{Was event newly created?}
    CheckCreated -- No (Duplicate) --> CheckStatus{Status == PROCESSED?}
    CheckStatus -- Yes --> ReturnIdempotent[Return 200: Event already processed]

    CheckCreated -- Yes (First Time) --> VerifySignature[Verify Cryptographic Signature]
    VerifySignature -- Valid --> UpdateSub[Apply Event: Update Subscription Status & Period]
    UpdateSub --> MarkProcessed[Mark WebhookEvent: PROCESSED]
    MarkProcessed --> ReturnSuccess[Return 200: Subscription updated]

    VerifySignature -- Invalid --> MarkFailed[Mark WebhookEvent: FAILED]
    MarkFailed --> Return400[Return 400: Invalid signature]
```
