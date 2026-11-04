# Developer Integration Guide — Building Apps on the SaaS Foundation

This guide explains how to plug an entirely new business application into the **Django SaaS Foundation** in minutes, using clean conventions and without modifying platform core code.

---

## 1. Quick Tutorial: Building a New Module (e.g. `apps.contacts`)

### Step 1: Create the App Directory & Models
Create `apps/contacts/models.py`. Ensure tenant models do **not** have foreign keys to central models (such as `Tenant` or `User`); instead, use integer fields like `owner_id = models.BigIntegerField(db_index=True)`:

```python
# apps/contacts/models.py
from django.db import models

class Contact(models.Model):
    first_name = models.CharField(max_length=100)
    last_name = models.CharField(max_length=100, blank=True)
    email = models.EmailField(blank=True)
    owner_id = models.BigIntegerField(db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
```

### Step 2: Register with Tenant Database Routing
In `config/settings.py`, add your app to `TENANT_DATABASE_APPS` and `INSTALLED_APPS`:

```python
# config/settings.py
INSTALLED_APPS = [
    # ...
    "apps.contacts",
]

TENANT_DATABASE_APPS = {"projects", "contacts"}
```

Django will now automatically route all queries for `Contact` to the active tenant's isolated database.

### Step 3: Register Dynamic Quotas with QuotaRegistry
In `apps/contacts/apps.py`, implement `ready()` to register the quota hook:

```python
# apps/contacts/apps.py
from django.apps import AppConfig

class ContactsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.contacts"

    def ready(self):
        from apps.subscriptions.quota import quota_registry

        def _count_contacts(subscription, tenant_database):
            from apps.contacts.models import Contact
            return Contact.objects.using(tenant_database).count()

        quota_registry.register(
            "contacts",
            counter=_count_contacts,
            limit_key="contacts",
            display_name="CRM Contacts",
        )
```

Now `subscription.plan.usage_limits["contacts"]` automatically applies, and `/api/subscription/usage/` includes contacts in its JSON payload without any changes to `apps.subscriptions`!

### Step 4: Implement REST ViewSets with RBAC & Quota Enforcement
In `apps/contacts/views.py`:

```python
# apps/contacts/views.py
from rest_framework import viewsets
from rest_framework.permissions import IsAuthenticated
from rest_framework.exceptions import PermissionDenied

from apps.contacts.models import Contact
from apps.contacts.serializers import ContactSerializer
from apps.subscriptions.quota import quota_registry
from apps.subscriptions.services import get_current_subscription
from apps.tenants.models import Membership

class ContactViewSet(viewsets.ModelViewSet):
    serializer_class = ContactSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        alias = self.request.tenant.database_alias
        return Contact.objects.using(alias).all()

    def check_permissions(self, request):
        super().check_permissions(request)
        if request.method not in ["GET", "HEAD", "OPTIONS"]:
            membership = Membership.objects.using("default").get(
                tenant=request.tenant, user=request.user
            )
            if membership.role == Membership.Role.VIEWER:
                raise PermissionDenied("Viewers cannot modify contacts.")

    def perform_create(self, serializer):
        sub = get_current_subscription(self.request.tenant)
        quota_registry.enforce(sub, "contacts", tenant_database=self.request.tenant.database_alias)
        serializer.save(owner_id=self.request.user.pk)
```

### Step 5: Register URLs
In `config/urls.py`:

```python
from apps.contacts.views import ContactViewSet

router.register("contacts", ContactViewSet, basename="contact")
```

### Step 6: Apply Schema Migrations
```bash
# Generate migration file
python manage.py makemigrations contacts

# Migrate active tenant databases
python manage.py migrate_tenants
```

---

## 2. Local Development Runbook

### Prerequisites
- Python 3.12+
- PostgreSQL 16+ running on `localhost:5432` (`app:app` on DB `app`, admin on `postgres`)
- Redis 7+ running on `localhost:6379`

### Environment Variables
Configure `.env` or set PowerShell environment:
```powershell
$env:DJANGO_ENV="development"
$env:DJANGO_DEBUG="true"
$env:DJANGO_SECRET_KEY="dev-secret-key-for-local-development-only-50-chars-long-12345"
$env:DATABASE_URL="postgresql://app:app@localhost:5432/app"
$env:TENANT_DATABASE_ADMIN_URL="postgresql://app:app@localhost:5432/postgres"
$env:REDIS_URL="redis://localhost:6379/0"
```
*(Note: `DJANGO_SECRET_KEY` must be at least 50 characters long and cannot contain forbidden placeholder words like `change-me`, `changeme`, `placeholder`, or `your-secret-key`)*.

### Running Commands
```bash
# Apply central database migrations
python manage.py migrate

# Migrate tenant databases
python manage.py migrate_tenants

# Start development server
python manage.py runserver 8000

# Start Celery asynchronous worker
celery -A config worker --loglevel=info

# Start Celery Beat scheduler
celery -A config beat --loglevel=info

# Run benchmark suite
python scripts/benchmark_performance.py

# Run complete end-to-end verification
python scripts/test_complete_e2e_workflow.py
```

### Running Test Suites
```powershell
# 1. Fast in-memory SQLite suite (skips PostgreSQL-only multi-DB tests):
$env:DJANGO_ENV="test"
$env:DJANGO_SECRET_KEY="local-test-secret-min-50-chars-long-for-testing-purposes-123"
$env:DJANGO_ALLOW_DEFAULT_TENANT="true"
pytest -q

# 2. Complete PostgreSQL suite (executes all tenant isolation & recovery tests):
$env:DJANGO_ENV="test"
$env:DJANGO_SECRET_KEY="local-test-secret-min-50-chars-long-for-testing-purposes-123"
$env:DJANGO_DEBUG="true"
$env:DATABASE_URL="postgresql://app:app@localhost:5432/app"
$env:DJANGO_TENANT_DATABASES='{"tenant_a":"postgresql://app:app@localhost:5432/tenant_a","tenant_b":"postgresql://app:app@localhost:5432/tenant_b"}'
$env:TENANT_DATABASE_ADMIN_URL="postgresql://app:app@localhost:5432/postgres"
$env:DJANGO_ALLOW_DEFAULT_TENANT="true"
pytest -q
```
