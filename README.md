# Django SaaS Foundation

A production-hardened, commercial-grade Django REST Framework boilerplate for organization-based multi-tenant SaaS applications. Built on Python 3.13, Django 5.2, PostgreSQL 17, and Redis 7.

---

## Key Features

- **Separate-Database Multi-Tenancy:** Physical PostgreSQL database per organization with zero cross-tenant data leakage.
- **Dynamic Host & Header Routing:** Resolves tenant context via Subdomain (`acme.domain.com`) or `X-Organization` header with thread-local `ContextVar` isolation.
- **Stateless JWT Authentication:** SimpleJWT with 15-minute access tokens, refresh rotation, and token logout revocation (`POST /api/auth/logout/`).
- **Granular 4-Tier RBAC:** Owner, Admin, Member, and Viewer roles with server-side permission enforcement and Last Owner protection.
- **Cryptographic Invitations:** Single-use SHA-256 hashed invitation tokens with 7-day expiration and invitee email matching.
- **Universal Decoupled Quota Engine:** Extensible registry (`QuotaRegistry`) enforcing atomic resource limits across any consumer app.
- **Transactional Outbox Pattern:** Atomic event persistence within database transactions and row-locked Celery batch dispatching.
- **Audit Logging System:** Centralized audit logs capturing actor, IP, timestamp, tenant, and sanitizing sensitive credentials.
- **Consumer App #1 (TaskFlow):** Complete Kanban project and task management application with a responsive web dashboard (`templates/dashboard.html`).
- **Consumer App #2 (CRM Contacts):** Plug-and-play contacts and notes app demonstrating zero-core-modification extensibility.
- **Enterprise Security Headers:** Built-in Content-Security-Policy (CSP), Permissions-Policy, HSTS, X-Frame-Options DENY, and X-Request-ID tracing.

---

## Architectural Documentation

Full engineering and deployment documentation is available in the `docs/` directory:

- [Security Audit & Vulnerability Assessment](docs/SECURITY_AUDIT.md)
- [Production Readiness & Deployment Audit](docs/PRODUCTION_READINESS.md)
- [PostgreSQL Backup & Disaster Recovery Runbook](docs/BACKUP_RESTORE.md)
- [Fresh Developer Onboarding & Validation Guide](docs/DEVELOPER_VALIDATION.md)
- [Performance, Scalability & Concurrency Benchmark](docs/PERFORMANCE_REPORT.md)
- [Commercial Release Checklist & Product Launch Package](docs/COMMERCIAL_RELEASE_CHECKLIST.md)
- [Architecture & Isolation Design](docs/architecture.md)
- [Capability & Maturity Matrix](docs/foundation-capability-matrix.md)

---

## Stack & Prerequisites

- **Python:** 3.13+
- **Database:** PostgreSQL 17+ (or SQLite for local unit test runs)
- **Cache & Broker:** Redis 7+
- **Containers:** Docker Desktop / Docker Engine with Docker Compose v2

---

## Quick Start (Fresh Developer Setup)

### 1. Clone & Setup Virtual Environment
```bash
git clone <repo-url> django-saas-boilerplate
cd django-saas-boilerplate

# Create and activate virtual environment
python -m venv .venv
source .venv/bin/activate       # On Linux/macOS
.venv\Scripts\Activate.ps1       # On Windows PowerShell

# Install dependencies
pip install --upgrade pip
pip install -e ".[dev]"
```

### 2. Configure Environment
```bash
cp .env.example .env             # Linux/macOS
Copy-Item .env.example .env     # Windows PowerShell
```
Generate and set a secure 50+ character secret key in `.env`:
```bash
python -c "import secrets; print(secrets.token_urlsafe(60))"
```

### 3. Run Migrations & Start Server
```bash
# Apply central database migrations
python manage.py migrate --database default

# Start development server
python manage.py runserver 0.0.0.0:8000
```
Open <http://localhost:8000> in your browser to view the SaaS Dashboard.

---

## Running with Docker Compose

The Compose stack starts PostgreSQL 17, Redis 7, Django Gunicorn API, Celery worker, and Celery Beat:

```bash
# Build and start services
docker compose up -d

# View logs
docker compose logs -f

# Check status
docker compose ps
```

---

## Testing & Verification Commands

```bash
# Fast full unit test suite (SQLite, 146 tests in ~30s)
python -m pytest -q

# Security regression test suite
python -m pytest apps/tenants/test_security_audit_regressions.py -v

# Live PostgreSQL 17 tenant isolation and provisioning suite
python -m pytest apps/projects/test_postgres_tenant_isolation.py apps/tenants/test_provisioning.py -v

# Backup and restore disaster recovery validation
python scripts/test_backup_restore.py

# Multi-tenant concurrency & performance benchmark
python scripts/benchmark_concurrency_and_routing.py

# Complete end-to-end SaaS workflow test
python scripts/test_complete_e2e_workflow.py

# Real-world TaskFlow and CRM application test
python scripts/test_sample_saas_app.py

# Production deployment check
python manage.py check --deploy

# Code formatting and lint check
python -m ruff check apps config
```

---

## API Endpoints Reference

| HTTP Method | Route | Description |
| :--- | :--- | :--- |
| `GET` | `/` or `/dashboard/` | Interactive SaaS web application dashboard |
| `GET` | `/api/health/` | Active PostgreSQL health check probe |
| `GET` | `/api/docs/` | Interactive Swagger UI documentation |
| `GET` | `/api/redoc/` | Interactive ReDoc API reference |
| `POST` | `/api/auth/register/` | Self-serve user registration |
| `POST` | `/api/auth/token/` | Obtain JWT access and refresh token pair |
| `POST` | `/api/auth/token/refresh/` | Refresh expired access token |
| `POST` | `/api/auth/logout/` | Blacklist refresh token upon user sign-out |
| `GET, POST` | `/api/organizations/` | List or create organizations and provision tenant DBs |
| `GET` | `/api/members/` | List organization members |
| `GET, PATCH, DELETE` | `/api/members/{id}/` | Update member role or remove member (RBAC protected) |
| `GET, POST` | `/api/invitations/` | List or issue cryptographic team invitations |
| `POST` | `/api/invitations/{id}/revoke/` | Revoke a pending invitation |
| `POST` | `/api/invitations/accept/` | Accept team invitation via token |
| `GET, POST` | `/api/projects/` | List or create tenant-scoped projects (quota enforced) |
| `GET, PUT, PATCH, DELETE` | `/api/projects/{id}/` | Retrieve, update, or delete project |
| `GET, POST` | `/api/tasks/` | List or create Kanban tasks in project |
| `GET, PATCH, DELETE` | `/api/tasks/{id}/` | Retrieve, update status, or delete task |
| `GET, POST` | `/api/contacts/` | List or create CRM contacts (quota enforced) |
| `GET, PATCH, DELETE` | `/api/contacts/{id}/` | Retrieve, update, or delete CRM contact |
| `GET` | `/api/plans/` | List available subscription plans and limits |
| `GET` | `/api/subscription/` | Current organization subscription status |
| `GET` | `/api/subscription/usage/` | Real-time resource usage vs quota limits |
| `POST` | `/api/subscription/change-plan/` | Upgrade or downgrade subscription plan |
| `POST` | `/api/subscription/cancel/` | Cancel subscription |
| `GET` | `/api/audit-logs/` | Query organization audit events (Owner/Admin only) |

---

## Adding New Applications (Extensibility)

To plug in a new business module (e.g. `apps.invoices`):
1. Create `apps/invoices/models.py`. Reference `owner_id = models.BigIntegerField(db_index=True)` rather than direct cross-database foreign keys.
2. In `config/settings.py`, append `"apps.invoices"` to `INSTALLED_APPS` and `TENANT_DATABASE_APPS`.
3. In `apps/invoices/apps.py`, hook usage counters into `quota_registry.register(...)`.
4. Run `python manage.py makemigrations invoices` and `python manage.py migrate_tenants`.
Django automatically routes all queries for the new module to the active tenant's isolated database.

---

## Commercial License & Support

Commercial Source-Available License. See `docs/COMMERCIAL_RELEASE_CHECKLIST.md` for licensing tiers, deployment policies, and commercial support details.
