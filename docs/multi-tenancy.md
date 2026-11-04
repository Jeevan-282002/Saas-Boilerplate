# Multi-Tenancy Engineering Guide

The foundation implements a **Separate Database per Tenant** multi-tenancy model for PostgreSQL, delivering strict regulatory data isolation, individual database backup/restore capabilities, and eliminating cross-tenant query contamination risks.

---

## 1. Tenant Lifecycle State Machine

Each organization transitions through deterministic lifecycle states:

```mermaid
stateDiagram-v2
    [*] --> PENDING: Organization Creation API (/api/organizations/)
    PENDING --> READY: provision_tenant_database() [DB created, Migrations applied]
    PENDING --> FAILED: Provisioning Error (Transient retries exhausted)

    READY --> SUSPENDED: Admin sets is_active=False
    SUSPENDED --> READY: Admin sets is_active=True

    READY --> DEPROVISIONED: deprovision_tenant_database() [Terminates connections, DROP DB]
    SUSPENDED --> DEPROVISIONED: deprovision_tenant_database()
    DEPROVISIONED --> [*]
```

### Lifecycle Guarantees:
- **`PENDING`**: Database alias generated (`tenant_<32-char-hex>`). Access to tenant endpoints is blocked (`403 Forbidden` / `503 Service Unavailable`).
- **`READY`**: Dedicated database provisioned, schema fully migrated, routing active.
- **`SUSPENDED` (`is_active=False`)**: Database remains intact, but all user and API access is rejected (HTTP 404 via host lookup, HTTP 403 via organization header).
- **`DEPROVISIONED`**: Active PostgreSQL backends terminated (`pg_terminate_backend`), dynamic connection pool cleaned up, and database dropped cleanly.

---

## 2. Dynamic Database Provisioning Protocol

Tenant database provisioning executes autonomously via `apps/tenants/provisioning.py`:

```mermaid
sequenceDiagram
    autonumber
    participant Client as API Client
    participant View as OrganizationListView
    participant Service as Provisioning Service
    participant AdminDB as Postgres Admin Connection
    participant TenantDB as New Tenant Database

    Client->>View: POST /api/organizations/ {name: "Acme Corp"}
    View->>View: Create Tenant record (status=PENDING, alias=tenant_hex)
    View->>Service: provision_tenant_database(tenant)
    Service->>AdminDB: Connect via TENANT_DATABASE_ADMIN_URL
    Service->>AdminDB: SELECT pg_advisory_lock(hashtext(alias))

    alt Database does not exist
        Service->>AdminDB: CREATE DATABASE tenant_hex OWNER <configured_user>
    else Database exists and owned by configured user
        Note over Service: Safely reuses database for idempotent migration
    end

    Service->>Service: register_tenant_database(alias)
    Service->>TenantDB: call_command('migrate', database=alias)
    Service->>AdminDB: SELECT pg_advisory_unlock(hashtext(alias))
    Service->>View: Update Tenant status=READY
    View-->>Client: 201 Created (Tenant ready for requests)
```

### Transient Failure Resilience
If a transient PostgreSQL connection error occurs during provisioning (`SQLSTATE 53300`, `57P01`, `57P02`, `57P03`), the provisioner automatically retries with exponential backoff up to 3 attempts before raising an operational exception.

---

## 3. Safe Tenant Deprovisioning & Deletion

When an organization is deleted, orphan databases and locked connections are prevented using `deprovision_tenant_database(tenant)`:

```python
from apps.tenants.provisioning import deprovision_tenant_database

# Autonomous deprovisioning:
deprovision_tenant_database(tenant)
```

### Internal Deprovisioning Protocol:
1. **Connection Pool Deregistration**:
   Closes any open Django connection wrappers in `django.db.connections[alias]` and pops the entry from `connections.databases` under thread lock.
2. **PostgreSQL Backend Termination**:
   Connects to the PostgreSQL admin database and terminates active client queries:
   ```sql
   SELECT pg_terminate_backend(pid)
   FROM pg_stat_activity
   WHERE datname = %s AND pid <> pg_backend_pid();
   ```
3. **Database Drop**:
   Executes `DROP DATABASE IF EXISTS <alias>` safely under advisory locking.
4. **Audit State**:
   Marks the tenant record's `provisioning_status` as `deprovisioned`.

---

## 4. Multi-Tenant Schema Migrations (`migrate_tenants`)

Deploying schema updates across hundreds or thousands of tenant databases is managed through the built-in `migrate_tenants` command:

### Usage Examples:
```bash
# Preview unapplied migrations across all active tenant databases
python manage.py migrate_tenants --plan

# Run migrations across all active tenant databases
python manage.py migrate_tenants

# Migrate a specific tenant database by organization slug
python manage.py migrate_tenants --tenant acme-corp

# Continue running across other tenants if one encounters an error
python manage.py migrate_tenants --continue-on-error
```

---

## 5. Programmatic Tenant Context Management

For background jobs, command-line utilities, and inter-service operations, developers use `tenant_context` or the `@with_tenant` decorator:

### Using Context Manager:
```python
from apps.tenants.context import tenant_context
from apps.projects.models import Project

# Code inside the context automatically routes to tenant_a's database
with tenant_context("tenant_4a89e13568c34f788162e71285eeca34"):
    projects = Project.objects.all()  # Queries tenant_a DB
# Outside context, thread-local alias automatically resets to None
```

### Using Decorator:
```python
from apps.tenants.context import with_tenant

@with_tenant(tenant)
def process_nightly_analytics():
    # Automatically executes against tenant.database_alias
    pass
```
