# Decoupling Guide: How to Remove or Replace TaskFlow Demo Apps

The **Django SaaS Foundation** is designed to provide production-grade multi-tenancy, RBAC, organizations, subscriptions, quotas, and audit logging as reusable infrastructure.

**TaskFlow** (`apps/projects`) and the demo CRM (`apps/contacts`) are purely reference/demonstration applications built on top of this foundation.

---

## Architecture of the Separation

The project explicitly isolates Foundation code from Demo Product code:

```
Django SaaS Foundation (Control Plane & Infrastructure)
├── apps/common/            # Foundation middleware, tasks, outbox, telemetry, core views
├── apps/tenants/           # Multi-tenancy routing, organizations, members, invitations, RBAC
├── apps/subscriptions/     # Plans, feature flags, quotas, webhook billing
└── templates/              # Core SaaS foundation templates (auth, dashboard shell)
        │
        │ Cleanly separated via DEMO_SAAS_APPS
        ▼
Demo SaaS Application (Reference Implementation)
├── apps/projects/          # TaskFlow (Projects, Tasks, Kanbans)
└── apps/contacts/          # Demo CRM (Contacts, CRM workflows)
```

### Decoupling Guarantees
1. **Zero Downward Dependencies**: Foundation apps (`apps.common`, `apps.tenants`, `apps.subscriptions`) never import from `apps.projects` or `apps.contacts`.
2. **Conditional URL Routing**: In [`config/urls.py`](../config/urls.py), demo routes are mounted dynamically only if `apps.projects` is present in `settings.INSTALLED_APPS`.
3. **Dynamic Tenant Router**: In [`config/settings.py`](../config/settings.py), `TENANT_DATABASE_APPS` inspects `INSTALLED_APPS` dynamically instead of hardcoding demo app names.
4. **Foundation Dashboard**: [`DashboardView`](../apps/common/views.py) and [`DashboardStatsView`](../apps/common/views.py) live inside `apps/common/views.py`. If `apps.projects` is removed, the dashboard still renders foundation metrics (users, organization details, subscription tiers, quotas) safely without errors.

---

## How to Remove TaskFlow (2 Steps)

### Step 1: Remove Demo Apps from `config/settings.py`

Open [`config/settings.py`](../config/settings.py) and find `DEMO_SAAS_APPS`:

```python
# Before
DEMO_SAAS_APPS = [
    "apps.projects",
    "apps.contacts",
]

# After (Comment out or empty the list)
DEMO_SAAS_APPS = []
```

### Step 2: Delete or Archive the Demo App Folders

You can safely delete the directories:
- `apps/projects/`
- `apps/contacts/`

```bash
# Windows PowerShell
Remove-Item -Recurse -Force apps\projects, apps\contacts

# Linux/macOS
rm -rf apps/projects apps/contacts
```

---

## How to Plug In Your Own SaaS Application

To build your own SaaS product (e.g., `apps/analytics` or `apps/inventory`) on top of the Foundation:

1. Create your Django app inside `apps/`:
   ```bash
   python manage.py startapp my_product apps/my_product
   ```
2. Inherit tenant models from `TenantModelBase` if multi-tenant isolated:
   ```python
   # apps/my_product/models.py
   from django.db import models

   class ProductItem(models.Model):
       name = models.CharField(max_length=255)
       created_at = models.DateTimeField(auto_now_add=True)
   ```
3. Register your app in `config/settings.py`:
   ```python
   SAAS_APPS = [
       "apps.my_product",
   ]
   INSTALLED_APPS = DJANGO_CORE_APPS + THIRD_PARTY_APPS + FOUNDATION_APPS + SAAS_APPS
   ```
   If your app uses tenant databases, add it to `TENANT_DATABASE_APPS`:
   ```python
   TENANT_DATABASE_APPS = {"my_product"}
   ```
4. Define your API routes in `apps/my_product/urls.py` and include them in `config/urls.py`:
   ```python
   if "apps.my_product" in settings.INSTALLED_APPS:
       urlpatterns.append(path("api/v1/product/", include("apps.my_product.urls")))
   ```
