# Django SaaS Foundation

### Build Your SaaS. Not Your Infrastructure.

[![Python](https://img.shields.io/badge/Python-3.13+-3776AB?style=flat&logo=python&logoColor=white)](https://www.python.org/)
[![Django](https://img.shields.io/badge/Django-5.2+-092E20?style=flat&logo=django&logoColor=white)](https://www.djangoproject.com/)
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL-17+-4169E1?style=flat&logo=postgresql&logoColor=white)](https://www.postgresql.org/)
[![Redis](https://img.shields.io/badge/Redis-7+-DC382D?style=flat&logo=redis&logoColor=white)](https://redis.io/)
[![Celery](https://img.shields.io/badge/Celery-5.4+-37814A?style=flat&logo=celery&logoColor=white)](https://docs.celeryq.dev/)
[![Docker](https://img.shields.io/badge/Docker-Compose_v2-2496ED?style=flat&logo=docker&logoColor=white)](https://www.docker.com/)
[![Tests](https://img.shields.io/badge/Tests-152_Passed-success?style=flat)](TEST_REPORT.md)

A production-ready, product-independent Django SaaS Foundation designed to accelerate multi-tenant B2B application development. It provides essential infrastructure—including database-per-tenant isolation, 4-tier RBAC, subscription quotas, and audit logging—so developers can focus on building customer-facing products.

---

## What Is This Foundation?

Django SaaS Foundation is a reusable architecture for building multi-tenant SaaS applications.

Unlike basic Django boilerplates, it provides database-per-tenant isolation, organization management, authentication, access control, subscription management, quota enforcement, audit logging, and reliable background processing out of the box.

## Problems It Solves

| SaaS Development Challenge           | Foundation Solution                                           |
| ------------------------------------ | ------------------------------------------------------------- |
| Building authentication from scratch | Stateless SimpleJWT with token rotation and logout revocation |
| Organization and team onboarding     | Multi-tenant provisioning and secure invitations              |
| Customer data isolation              | PostgreSQL database-per-tenant architecture                   |
| Access control and permissions       | Four-tier RBAC: Owner, Admin, Member, Viewer                  |
| Subscription management              | Free, Pro, and Business plans                                 |
| Resource limit enforcement           | Extensible `QuotaRegistry`                                    |
| Activity and compliance tracking     | Centralized audit logging                                     |
| Reliable background processing       | Transactional Outbox with tenant-aware Celery tasks           |

## Key Features

* **Multi-Tenancy:** Physical database isolation with subdomain and `X-Organization` header routing.
* **JWT Authentication:** Access tokens, refresh rotation, and token revocation.
* **Organization & RBAC:** Organization management, secure invitations, and four-tier permissions.
* **Subscription Management:** Subscription plans, usage tracking, and configurable quotas.
* **Quota Engine:** Pluggable `QuotaRegistry` for consumer applications.
* **Audit Logging:** Activity tracking with sensitive credential sanitization.
* **Background Processing:** Transactional Outbox and tenant-aware Celery tasks.
* **Extensible Architecture:** Optional TaskFlow and CRM Contacts reference applications.
* **Security:** CSP, HSTS, Permissions-Policy, X-Frame-Options, and request correlation IDs.

## Architecture

```mermaid
flowchart LR
    Client["Client / API Consumer"] --> Router["Tenant Middleware & Router"]

    Router --> CentralDB[("Central Database<br/>Users, Organizations, Plans, Audit")]
    Router --> TenantDBs[("Isolated Tenant Databases<br/>Customer A, Customer B")]
    Router --> Celery["Celery Workers & Beat"]
    Celery --> Redis[("Redis Broker / Cache")]
```

**Foundation Core:** `apps.common`, `apps.tenants`, and `apps.subscriptions` provide reusable SaaS infrastructure.

**Consumer Applications:** `apps.projects` (TaskFlow) and `apps.contacts` (CRM) are optional reference applications. They can be disabled using `DJANGO_ENABLE_DEMO_APPS=false` without modifying the Foundation core.

## Technology Stack

| Layer             | Technology            | Version |
| ----------------- | --------------------- | ------- |
| Runtime           | Python                | 3.13+   |
| Framework         | Django                | 5.2+    |
| API               | Django REST Framework | 3.15+   |
| Authentication    | SimpleJWT             | 5.3+    |
| Database          | PostgreSQL            | 17+     |
| Cache & Broker    | Redis                 | 7+      |
| Background Tasks  | Celery                | 5.4+    |
| API Documentation | drf-spectacular       | 0.28+   |
| Containers        | Docker Compose        | v2      |

## Quick Start

### 1. Clone the Repository

```bash
git clone https://github.com/Jeevan-282002/Saas-Boilerplate.git django-saas-foundation
cd django-saas-foundation
```

### 2. Create Virtual Environment

**Linux / macOS:**

```bash
python3 -m venv .venv
source .venv/bin/activate
```

**Windows PowerShell:**

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
```

### 3. Install Dependencies

```bash
pip install --upgrade pip
pip install -e ".[dev]"
```

### 4. Configure Environment

**Linux / macOS:**

```bash
cp .env.example .env
```

**Windows PowerShell:**

```powershell
Copy-Item .env.example .env
```

Generate a secure secret key:

```bash
python -c "import secrets; print(secrets.token_urlsafe(60))"
```

Add the generated value to `DJANGO_SECRET_KEY` in `.env` and configure the required database and Redis settings.

### 5. Run Migrations and Start Server

```bash
python manage.py migrate --database default
python manage.py runserver 0.0.0.0:8000
```

* Dashboard: http://localhost:8000/
* Swagger UI: http://localhost:8000/api/docs/

### Docker Compose

```bash
docker compose up -d --build
docker compose ps
docker compose logs -f
```

## Demo Videos

1. **SaaS Foundation Architecture & Overview** — *(Coming soon)*
2. **TaskFlow SaaS Application Demo** — *(Coming soon)*
3. **Foundation Installation & Setup Tutorial** — *(Coming soon)*

## Build Your Own SaaS Application

Use the Foundation to create your own consumer application.

1. Disable optional demo applications using `DJANGO_ENABLE_DEMO_APPS=false`.
2. Create a new application, for example `apps/invoices/`.
3. Define tenant-specific models using tenant-safe identifiers.
4. Register the application with the tenant database configuration.
5. Register resource quotas using `QuotaRegistry`.
6. Implement your APIs and business logic.
7. Generate migrations and run `migrate_tenants`.
8. Test tenant isolation and application functionality.

Example quota registration:

```python
from apps.subscriptions.quota import quota_registry

quota_registry.register(
    "invoices",
    lambda subscription, db: Invoice.objects.using(db).count()
)
```

See the [TaskFlow Replacement Guide](docs/how_to_delete_or_replace_taskflow.md) for more details.

## Automated Testing

| Verification                      |                        Result |
| --------------------------------- | ----------------------------: |
| Configuration A — Full Suite      |         152 passed, 2 skipped |
| Configuration B — Foundation Only |        105 passed, 11 skipped |
| Fresh Database Migrations         | 20 core tables, 0 demo tables |
| Foundation Isolation Checks       |                    9/9 passed |
| Database Router Checks            |                    3/3 passed |
| Ruff Code Quality                 |             All checks passed |

*Note: Configuration A skips two tests requiring PostgreSQL `CREATEDB` privileges. Configuration B skips demo endpoint tests because demo applications are disabled.*

## Documentation

| Document                                                                | Description                       |
| ----------------------------------------------------------------------- | --------------------------------- |
| [Architecture & Isolation](docs/architecture.md)                        | Multi-tenant architecture         |
| [Multi-Tenancy Guide](docs/multi-tenancy.md)                            | Tenant routing and provisioning   |
| [Subscriptions & Quotas](docs/subscriptions-quotas.md)                  | Quota and subscription management |
| [TaskFlow Replacement Guide](docs/how_to_delete_or_replace_taskflow.md) | Consumer application decoupling   |
| [Developer Guide](docs/developer-guide.md)                              | Setup and development workflow    |
| [Security Audit](docs/SECURITY_AUDIT.md)                                | Security assessment               |
| [Production Readiness](docs/PRODUCTION_READINESS.md)                    | Deployment considerations         |
| [Commercial Release Checklist](docs/COMMERCIAL_RELEASE_CHECKLIST.md)    | Licensing and commercial terms    |

## License & Contact

**License:** Commercial Source-Available License. Refer to the [Commercial Release Checklist](docs/COMMERCIAL_RELEASE_CHECKLIST.md) for licensing terms.

**Project Owner:** [Jeevan-282002](https://github.com/Jeevan-282002)

**Repository:** [Django SaaS Foundation](https://github.com/Jeevan-282002/Saas-Boilerplate)

For technical questions, collaboration, or SaaS development enquiries, please use the [GitHub Issues](https://github.com/Jeevan-282002/Saas-Boilerplate/issues) section.
