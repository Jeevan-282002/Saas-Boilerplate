# Architecture & System Design

The **Django SaaS Foundation** is architected as an enterprise-grade, multi-tenant Software-as-a-Service platform. It provides physical database isolation per tenant, an extensible universal quota and billing engine, asynchronous background execution, and decoupled consumer applications.

---

## 1. High-Level Architectural Overview

The platform cleanly separates the **Central Platform Schema** (managing identities, organizations, memberships, subscriptions, and outbox events) from **Tenant Databases** (storing customer business data such as Projects, Tasks, and CRM Contacts).

```mermaid
graph TD
    User([End User / API Client]) --> Gateway[Nginx / Reverse Proxy / SSL Ingress]
    Gateway --> Django[Django WSGI / ASGI App Server]

    subgraph Platform Core
        Django --> MW[Middleware Pipeline: Correlation -> Security/CSP -> Auth -> Tenant]
        MW --> CentralRouter[TenantDatabaseRouter]
        CentralRouter --> CentralDB[(PostgreSQL Central Database)]
        CentralDB --> CentralTables[Users / Tenants / Memberships / Subscriptions / Audit Logs / Outbox]
    end

    subgraph Dynamic Tenant Databases
        CentralRouter --> TenantDB1[(PostgreSQL Tenant DB 1: Acme Corp)]
        CentralRouter --> TenantDB2[(PostgreSQL Tenant DB 2: Beta Corp)]
        CentralRouter --> TenantDBN[(PostgreSQL Tenant DB N: ...)]
        TenantDB1 --> TenantApps1[Projects / Tasks / Contacts]
        TenantDB2 --> TenantApps2[Projects / Tasks / Contacts]
    end

    subgraph Asynchronous Infrastructure
        Django --> Redis[(Redis 7: Broker & Cache)]
        Worker[Celery Worker: TenantAwareTask] --> Redis
        Beat[Celery Beat: Cron Scheduler] --> Redis
        Worker --> CentralDB
        Worker --> TenantDB1
        Worker --> TenantDB2
    end
```

---

## 2. Request Processing & Middleware Pipeline

Every HTTP request traverses an ordered pipeline designed for zero-trust multi-tenancy, deterministic request tracing, and security header enforcement:

```mermaid
sequenceDiagram
    autonumber
    actor Client as API Client / Browser
    participant TraceMW as RequestCorrelationMiddleware
    participant SecMW as SecurityHeadersMiddleware
    participant AuthMW as AuthenticationMiddleware
    participant TenantMW as TenantMiddleware
    participant App as ViewSet / View
    participant Router as TenantDatabaseRouter
    participant DB as Tenant / Central DB

    Client->>TraceMW: HTTP Request (headers: Host, X-Organization, X-Request-ID)
    Note over TraceMW: Extract or generate UUID4 X-Request-ID; set ContextVar
    TraceMW->>SecMW: Forward Request
    SecMW->>AuthMW: Forward Request
    AuthMW->>TenantMW: Forward Request (request.user populated)

    alt Central Path (/api/auth/, /api/organizations/, /api/health/)
        Note over TenantMW: Route to default central database
    else Tenant Path (/api/projects/, /api/contacts/, /api/subscription/usage/)
        Note over TenantMW: Resolve Tenant by Host or X-Organization slug
        alt Tenant Inactive or Not Found by Host
            TenantMW-->>Client: 404 Not Found (no active tenant configured for host)
        else Tenant Inactive or Not Ready by Header
            TenantMW->>App: Forward with request.tenant = None
            App-->>Client: 403 Forbidden (tenant permission required)
        else Tenant Active & Ready
            Note over TenantMW: Dynamically register DB alias & set Thread Context
        end
    end

    TenantMW->>App: Process View Logic
    App->>Router: Query / Mutation
    Router->>DB: SQL Execution on Target Database
    DB-->>App: Queryset / Result
    App-->>TenantMW: HTTP Response
    TenantMW-->>SecMW: Injects Content-Security-Policy & Permissions-Policy
    SecMW-->>TraceMW: Injects X-Request-ID Header
    TraceMW-->>Client: HTTP Response with Security & Tracing Headers
```

---

## 3. Physical Database Partitioning & Routing Strategy

Django's default single-database model is superseded by `TenantDatabaseRouter`. The router maps model queries to database aliases based on the app label:

```mermaid
flowchart TD
    ModelOp[Database Operation on Model] --> CheckApp{Is app in TENANT_DATABASE_APPS?}

    CheckApp -- Yes: projects, contacts --> GetTenant[Read get_tenant_alias from ContextVar]
    GetTenant --> HasTenant{Is tenant alias set?}
    HasTenant -- Yes --> RouteTenant[Route to tenant_xxxxxxxxxxxx]
    HasTenant -- No (Fallback) --> RouteDefaultTenant[Route to default if ALLOW_DEFAULT_TENANT, else None]

    CheckApp -- No: auth, tenants, subscriptions, common --> RouteCentral[Route to default Central Database]

    RouteTenant --> TenantPostgres[(Tenant DB)]
    RouteCentral --> CentralPostgres[(Central DB)]
```

### Application Classification:
- **Central Applications (`default` database)**:
  - `apps.tenants`: Organization metadata, User memberships, Cryptographic invitations, Audit logging.
  - `apps.subscriptions`: Pricing plans, Tenant subscriptions, Webhook event history.
  - `apps.common`: Transactional outbox events, correlation tracking.
  - `django.contrib.auth`, `django.contrib.sessions`, `token_blacklist`: User credentials, JWT token states.
- **Tenant Applications (isolated per-tenant databases)**:
  - `apps.projects`: Projects, Tasks, Kanban boards.
  - `apps.contacts`: CRM Contacts, Notes.
  - *Future consumer modules*: Any application declared in `settings.TENANT_DATABASE_APPS`.

---

## 4. Decoupled Universal Quota Engine

Unlike naive SaaS boilerplates where subscriptions directly import business models, this platform employs a **Registry Pattern**:

```mermaid
classDiagram
    class QuotaRegistry {
        -_resources: dict[str, QuotaResource]
        +register(name, counter, limit_key, display_name)
        +unregister(name)
        +get_limit(subscription, name) int
        +get_usage(subscription, name, tenant_database) dict
        +get_all_usage(subscription, tenant_database) dict
        +check_quota(subscription, name, increment, tenant_database) bool
        +enforce(subscription, name, increment, tenant_database)
    }

    class QuotaResource {
        +name: str
        +counter: Callable
        +limit_key: str
        +display_name: str
    }

    class SubscriptionService {
        +get_usage(subscription, tenant_database)
        +enforce_user_limit(subscription)
    }

    class ConsumerAppProjects {
        +ready() Registers 'projects'
    }

    class ConsumerAppContacts {
        +ready() Registers 'contacts'
    }

    QuotaRegistry "1" *-- "many" QuotaResource
    SubscriptionService ..> QuotaRegistry : delegates all usage queries
    ConsumerAppProjects ..> QuotaRegistry : registers resource
    ConsumerAppContacts ..> QuotaRegistry : registers resource
```

---

## 5. Transactional Outbox & Background Processing

Dual-write inconsistencies (updating the database and publishing to a message queue in two disconnected steps) are eliminated using the **Transactional Outbox Pattern**:

```mermaid
flowchart LR
    subgraph HTTP Request Transaction
        API[API ViewSet] --> WriteDB[Mutate Business Entity]
        API --> Outbox[Insert OutboxEvent: Status PENDING]
        WriteDB & Outbox --> Commit[Atomic DB Commit]
    end

    subgraph Celery Asynchronous Dispatch
        Beat[Celery Beat Scheduler] --> DispatchTask[dispatch_outbox_events task]
        DispatchTask --> Fetch[SELECT FOR UPDATE SKIP LOCKED]
        Fetch --> Execute[Send Webhook / Email / Downstream Job]
        Execute --> MarkDone[UPDATE OutboxEvent: Status DISPATCHED]
    end

    Commit -.-> Fetch
```
