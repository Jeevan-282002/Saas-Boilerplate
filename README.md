# Django SaaS Foundation

A Django REST Framework starter for organization-based SaaS applications. It includes JWT authentication, organization membership and roles, PostgreSQL tenant databases, projects, subscription plans and quotas, audit events, and Redis-backed Celery jobs.

## Stack and prerequisites

- Python 3.13+
- Docker Desktop with Docker Compose v2 (or Docker Engine and the Compose plugin)
- Git

The local Compose stack runs PostgreSQL 17, Redis 7, the Django API, a Celery worker, and Celery Beat. Docker is the only service installation needed for the application stack.

## Fresh clone and local startup

Clone the repository, open its directory, then run:

```shell
python scripts/dev.py start
```

On Windows, if `python` is not Python 3.13, install host-side test tools with the Python launcher:

```powershell
py -3.13 scripts/dev.py install
python scripts/dev.py start
```

On Linux, use `python3.13` for the install command if needed:

```shell
python3.13 scripts/dev.py install
python3 scripts/dev.py start
```

The first start copies `.env.example` to `.env` only when `.env` does not already exist. It replaces the example secret with a cryptographically generated local secret, then builds and starts the Compose services, waits for service health checks, and applies central database migrations. Existing `.env` files and Compose database volumes are preserved.

The API is available at <http://localhost:8000>. Useful local endpoints:

- Health: `GET /api/health/`
- OpenAPI schema: `/api/schema/`
- Swagger UI: `/api/docs/`
- ReDoc: `/api/redoc/`

Useful service commands:

```shell
python scripts/dev.py status
python scripts/dev.py logs
python scripts/dev.py stop
```

`stop` stops and removes the Compose containers and network but preserves the PostgreSQL named volume. To intentionally remove local database data, use `docker compose down --volumes`; this is destructive.

## Environment configuration

`.env.example` contains local-only Compose defaults. The bootstrap script never replaces an existing `.env`. The settings include:

- `DJANGO_ENV`, `DJANGO_DEBUG`, `DJANGO_SECRET_KEY`, `DJANGO_ALLOWED_HOSTS`
- `DATABASE_URL`, `TENANT_DATABASE_ADMIN_URL`
- `REDIS_URL`, `DJANGO_CACHE_URL`
- Tenant defaults and domain suffix
- Host-published API, PostgreSQL, and Redis ports
- Development-only HTTPS and logging settings

The default credentials and service URLs are for local development only. Do not use them in a deployed environment. Production requires explicitly configured PostgreSQL, Redis, secret key, hosts, HTTPS, and proxy/security settings; review `.env.staging.example` and generate unique secrets and credentials for each deployment. Do not commit populated environment files.

To customize the Compose host ports, edit the corresponding values in your local `.env` before startup. The API defaults to `localhost:8000`, PostgreSQL to `localhost:5432`, and Redis to `localhost:6379`.

## Database and migrations

Compose starts PostgreSQL and Redis with health checks. The API container runs:

```shell
python manage.py migrate --database default
```

at startup before serving requests. Host-side commands below use the published local PostgreSQL port and are intended to run while the Compose database is up:

```shell
python scripts/dev.py migrate
python scripts/dev.py check
```

Organization creation provisions a separate PostgreSQL database for that organization and migrates its tenant-scoped apps. `TENANT_DATABASE_ADMIN_URL` must identify a database role allowed to create and own tenant databases. The local Compose role is privileged for development only.

## API, authentication, and organizations

Obtain a JWT pair with `POST /api/auth/token/` using the configured Django user credentials. Send the access token as `Authorization: Bearer <access-token>`. Refresh at `POST /api/auth/token/refresh/`.

The implemented API routes include:

| Route | Purpose |
|---|---|
| `GET, POST /api/organizations/` | List the caller's organizations or create and provision one |
| `GET, POST /api/projects/` | List or create tenant-scoped projects |
| `GET, PUT, PATCH, DELETE /api/projects/{id}/` | Read or change a project |
| `GET /api/members/`, `GET, PATCH, DELETE /api/members/{id}/` | Organization members |
| `GET, POST /api/invitations/` | List or create organization invitations |
| `POST /api/invitations/{id}/revoke/`, `POST /api/invitations/accept/` | Revoke or accept invitations |
| `GET /api/audit-logs/` | Read organization audit events |
| `GET /api/plans/` | List active plans |
| `GET /api/subscription/`, `GET /api/subscription/usage/` | Read organization subscription and quota usage |
| `POST /api/subscription/cancel/` | Cancel the current subscription |

Membership roles are owner, admin, member, and viewer. Permissions are enforced by the API; do not treat a client-supplied organization identifier as authorization. Requests are routed using the organization host or the `X-Organization` slug header. The generated local tenant domains end in `.localhost`; the header is convenient for local API clients.

## Tenant isolation and extension

Tenant and organization metadata, memberships, invitations, audit logs, plans, and subscriptions live in the central database. Project models are routed to each organization's separate PostgreSQL database. The tenant middleware selects a tenant from its active configured domain or organization header, and the database router uses the request tenant context for tenant-scoped apps.

To add an application:

1. Create it under `apps/` and add its `AppConfig` to `INSTALLED_APPS` in `config/settings.py`.
2. Add its URL routes to `config/urls.py` and implement serializers, permissions, and tests following the existing app patterns.
3. If its data belongs to each organization, add the app label to `TENANT_DATABASE_APPS`; create and verify migrations against tenant databases. Otherwise, keep its data central.
4. Add required environment variables to `.env.example` with safe local defaults, and document any deployment-only values separately.
5. Run checks and the test suite before deploying.

The API title and description are configurable through `DJANGO_PROJECT_NAME` and `DJANGO_API_DESCRIPTION`. Add business-specific plans and limits through the central `Plan` data model; this foundation provides subscription and quota state, not a payment-provider integration.

## Redis, Celery, and background jobs

Redis is configured as the Celery broker/result backend and Django cache backend outside debug mode. The Compose worker starts with the stack, and Beat runs the hourly subscription-expiry schedule. Existing tasks include `apps.projects.tasks.example_task` and `apps.subscriptions.tasks.expire_subscriptions`; the latter retries database operational failures with a bounded retry policy.

For local operation, inspect worker and Beat output with `python scripts/dev.py logs`. For deployments, run the API, worker, and Beat as separate processes and configure Redis access, persistence, monitoring, and credentials appropriately.

## Tests

Install the project's host-side development dependencies once:

```shell
python scripts/dev.py install
```

Start the local Compose services, then run:

```shell
python scripts/dev.py test
python scripts/dev.py check
```

The test command configures the host process to connect to the local Compose PostgreSQL instance and supplies the tenant database aliases used by PostgreSQL isolation tests. It does not silently substitute SQLite. Ruff is available in the installed development dependencies:

```shell
.venv/Scripts/ruff.exe check .       # Windows
.venv/bin/ruff check .               # Linux
```

## Troubleshooting

- **Docker is unavailable:** install/start Docker Desktop or Docker Engine with Compose, then rerun `python scripts/dev.py start`.
- **Port already in use:** change `DJANGO_API_PORT`, `POSTGRES_PORT`, or `REDIS_PORT` in `.env`, then restart the stack.
- **Services are still starting:** use `python scripts/dev.py status` and `python scripts/dev.py logs`.
- **Host-side tests cannot connect:** confirm the Compose database is healthy and that the configured PostgreSQL host port is reachable.
- **Tenant database provisioning fails:** confirm the configured tenant admin URL is reachable and its role can create databases.
- **Environment changes:** Compose reads `.env` when the stack starts; restart services after changing configuration.
