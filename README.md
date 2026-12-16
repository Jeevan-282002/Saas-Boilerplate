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

**Consumer Applications:** `apps.crm` (General-Purpose CRM), `apps.projects` (TaskFlow), and `apps.contacts` are optional multi-tenant applications. They can be disabled using `DJANGO_ENABLE_DEMO_APPS=false` without modifying the Foundation core.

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

## Quick Start (One-Command Local Setup)

> **Local Development vs. Production:** The `./saasforge setup` workflow below provisions a **local development environment** using Docker Compose (`DEBUG=true`, local HTTP on `127.0.0.1`, container-local credentials in `.env.example`). It is **not** a production deployment. For staging/production hardening, least-privilege PostgreSQL roles, TLS/HSTS, and managed secrets, refer to [`.env.staging.example`](.env.staging.example), [`scripts/init_staging_db.sql`](scripts/init_staging_db.sql), and the [Production Readiness Guide](docs/PRODUCTION_READINESS.md).

### 1. System Prerequisites

* **Docker** and **Docker Compose v2+** (Docker Desktop on Windows/macOS, or Docker Engine + Compose plugin on Linux/WSL2) — daemon must be running.
* **Python 3.8+** on the host (used by the cross-platform `saasforge` launcher; the application itself runs in Python 3.13 inside Docker).
* **Git** (or downloaded repository archive).

> **Guided Prerequisite Bootstrap:** If Python or Docker is missing (or Docker Desktop / Engine is stopped) when running interactively, `./saasforge setup` / `.\saasforge.ps1 setup` will ask for your confirmation and launch the native OS installer or service (`winget` + UAC on Windows, `brew` on macOS, `get.docker.com` / `systemctl` + `sudo` on Linux, or `uv` for standalone Python) — you only need to approve the OS permission prompt. On Windows, a one-time reboot may be required if Docker Desktop enables WSL 2 for the first time.

### 2. Download the Repository

```bash
git clone https://github.com/Jeevan-282002/Saas-Boilerplate.git Saas-Boilerplate
cd Saas-Boilerplate
```

### 3. Run One-Command Setup

**Linux / macOS / WSL:**

```bash
./saasforge setup
```

**Windows PowerShell:**

```powershell
.\saasforge.ps1 setup
```

> If Windows PowerShell script execution is restricted on your system, run:
> `powershell -ExecutionPolicy Bypass -File .\saasforge.ps1 setup`

### 4. What Happens Automatically

Executing `setup` runs an idempotent 10-step pipeline without overwriting existing `.env` secrets or deleting database volumes:

1. **System Requirements:** Verifies `docker`, `docker compose` v2+, and that the Docker daemon is running.
2. **Environment Initialization:** Creates `.env` from `.env.example` if missing and generates a cryptographically random `DJANGO_SECRET_KEY`. If `.env` already exists, validates mandatory PostgreSQL, Redis, Celery, and host variables while preserving your settings.
3. **Docker Image Build:** Builds the Python 3.13 application image from `Dockerfile`.
4. **PostgreSQL 17:** Starts `db` and waits for `pg_isready` and SQL readiness (`SELECT 1`).
5. **Redis 7:** Starts `redis` and waits for `redis-cli ping` (`PONG`).
6. **Django Migrations & Provisioning Check:** Runs `manage.py check`, applies central migrations (`migrate --database default`), verifies seeded plans (`free`, `pro`, `business`), checks `CREATEDB`/role privileges on `TENANT_DATABASE_ADMIN_URL`, verifies dynamic tenant alias registration, and migrates any existing `ready` tenants (`migrate_tenants`).
7. **Static Files:** Collects static assets and verifies `staticfiles/staticfiles.json`.
8. **Administrator Bootstrap:** Prompts interactively for an initial superuser (or reads `SAASFORGE_ADMIN_USERNAME`, `SAASFORGE_ADMIN_EMAIL`, and `SAASFORGE_ADMIN_PASSWORD` for non-interactive runs). Skips safely if an active administrator already exists.
9. **Application & Celery Services:** Starts `api` (Gunicorn), `worker` (Celery Worker), and `beat` (Celery Beat) and waits for container health checks.
10. **End-to-End Health Verification:** Probes `/api/health/`, `/api/docs/`, `/admin/login/`, PostgreSQL, Redis, Celery Beat schedule (`expire-subscriptions-hourly`), and executes a live Celery task round-trip.

### 5. Access the Application

Once setup completes:

* **SaaSForge CRM Portal:** http://localhost:8000/crm/
* **TaskFlow / Dashboard Root:** http://localhost:8000/
* **Health Check:** http://localhost:8000/api/health/
* **Swagger UI (OpenAPI):** http://localhost:8000/api/docs/
* **ReDoc:** http://localhost:8000/api/redoc/

### 6. Access Django Admin

Open **http://localhost:8000/admin/** and sign in with the administrator account created during setup. To create another administrator later:

```bash
./saasforge createsuperuser
```

### 7. Create Your First Organization

1. Register a user and obtain a JWT token:
   ```bash
   curl -s -X POST http://localhost:8000/api/auth/register/ \
     -H "Content-Type: application/json" \
     -d '{"username":"founder","email":"founder@example.com","password":"StrongPassword!123"}'

   TOKEN=$(curl -s -X POST http://localhost:8000/api/auth/token/ \
     -H "Content-Type: application/json" \
     -d '{"username":"founder","password":"StrongPassword!123"}' | python3 -c "import sys,json; print(json.load(sys.stdin)['access'])")
   ```
2. Create an organization (automatically provisions an isolated tenant database):
   ```bash
   curl -s -X POST http://localhost:8000/api/organizations/ \
     -H "Authorization: Bearer $TOKEN" \
     -H "Content-Type: application/json" \
     -d '{"name":"Acme Corp"}'
   ```
3. Access tenant-scoped endpoints using the `X-Organization: acme-corp` header (or `acme-corp.localhost:8000`).

### 8. How Tenant Databases Are Provisioned & Verified

When an organization is created via `POST /api/organizations/`, SaaSForge:
1. Creates a central `Tenant` record with a generated `tenant_<uuid>` alias (`provisioning_status=pending`).
2. Connects to PostgreSQL via `TENANT_DATABASE_ADMIN_URL`, acquires an advisory lock, runs `CREATE DATABASE tenant_<uuid> OWNER <default_user>`, registers the alias dynamically, and runs tenant-app migrations (`projects`, `contacts`, `crm`).
3. Assigns the default Free subscription plan and marks the tenant `ready`.

Verify the full tenant lifecycle (creation, migrations, routing, live Celery worker tenant-context execution, cross-tenant isolation, and cleanup of isolated test resources):

```bash
./saasforge verify-tenants
# Windows PowerShell:
.\saasforge.ps1 verify-tenants
```

### 9. Stop, Restart, and Check Status Safely

```bash
./saasforge status      # Show container states and health
./saasforge stop        # Stop containers without deleting PostgreSQL data
./saasforge restart     # Restart running services
./saasforge verify      # Re-run full runtime health verification
./saasforge setup       # Safe to re-run anytime; preserves data and .env
```

### 10. View Application Logs

```bash
./saasforge logs                # Follow logs from all services
./saasforge logs api worker     # Follow specific services
```

### 11. Troubleshooting Common Errors

* **Windows PowerShell execution policy error:** Run `powershell -ExecutionPolicy Bypass -File .\saasforge.ps1 setup` (or enable local scripts for your user with `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`).
* **Docker daemon not running:** Start Docker Desktop (Windows/macOS), enable WSL2 integration (WSL), or run `sudo systemctl start docker` (Linux), then re-run `./saasforge setup`.
* **Port already in use (`5432`, `6379`, `8000`):** Stop the conflicting local service or change `DJANGO_API_PORT`, `POSTGRES_PORT`, or `REDIS_PORT` in `.env` and re-run `./saasforge setup`.
* **Existing `.env` uses `localhost` for Postgres/Redis:** Inside Docker containers, `localhost` points to the container itself rather than `db` or `redis`. Confirm the prompt during setup to update hostnames to `db`/`redis` (your secrets are preserved).
* **Non-interactive CI / scripted setup:** Pass `--non-interactive` along with `SAASFORGE_ADMIN_USERNAME`, `SAASFORGE_ADMIN_EMAIL`, and `SAASFORGE_ADMIN_PASSWORD`.

### 12. Resetting Your Local Environment Safely

`./saasforge setup` and `./saasforge stop` **never** delete your database volumes. If you intentionally want to wipe all local PostgreSQL data and start from a clean slate:

```bash
./saasforge stop
docker compose down -v   # WARNING: Permanently deletes local postgres_data volume!
rm .env                  # Optional: regenerate a fresh .env on next setup
./saasforge setup
```

<details>
<summary>Manual Host Virtual Environment Workflow (for local IDE/pytest development)</summary>

```bash
python3 -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\Activate.ps1
pip install --upgrade pip
pip install -e ".[dev]"
./saasforge test            # Runs pytest against local Compose Postgres & Redis
```

</details>

---

## SaaSForge CRM Application (`/crm/`)

SaaSForge ships with a complete multi-tenant commercial CRM application powered by the Foundation's isolated tenant databases, RBAC (`OWNER` / `ADMIN` / `MEMBER` / `VIEWER`), quota engine, transactional outbox, and Celery scheduler:

* **Dashboard (`/crm/`):** Real-time Contacts, Companies, Leads, Open Pipeline, Weighted Forecast, Won Revenue, Conversion & Win rates, stage bar charts, upcoming tasks/activities, and recent organization updates.
* **Contacts & Companies (`/api/crm/contacts/`, `/api/crm/companies/`):** B2B company profiles, linked contacts, duplicate email/domain guards, lifecycle stages, slide-over detail drawer, pinned notes, and unified activity timelines (`/api/crm/timeline/`).
* **Leads & Atomic Conversion (`/api/crm/leads/`, `/api/crm/leads/{id}/convert/`):** Lead scoring (`0–100`), status/source filtering, and single-click atomic conversion into Company + Contact + Deal.
* **Deals & Sales Pipeline (`/api/crm/deals/`, `/api/crm/stages/`, `/api/crm/deals/kanban/`):** Configurable stages per tenant, drag-and-drop Kanban board, weighted revenue math, and atomic `move-stage` transitions.
* **Activities, Tasks & Reminders (`/api/crm/activities/`, `/api/crm/tasks/`, `/api/crm/notes/`):** Call/meeting/email/follow-up tracking (auto-updating `last_contacted_at`), priority tasks with overdue filtering, and periodic Celery reminder dispatch (`process_due_crm_reminders`).
* **Custom Fields, Sanitized CSV I/O & Reports (`/api/crm/custom-fields/`, `/api/crm/import/`, `/api/crm/export/`, `/api/crm/reports/`, `/api/crm/search/`):** Tenant-defined dynamic schema fields enforced server-side, formula-injection-safe CSV export, dry-run CSV import wizard, global search, and revenue/source/team analytics.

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
