# Django SaaS Foundation Audit

**Audit date:** 2026-11-01
**Scope:** Read-only review of the existing repository and its supplied tests, deployment files, and documentation. No existing files were modified.
**Validation basis:** Source and configuration inspection, plus review of the repository's existing [test report](./TEST_REPORT.md), [implementation status](./IMPLEMENTATION_STATUS.md), and [security review](./SECURITY_REVIEW.md). The reported test runs were not independently rerun during this audit.

## Executive summary

This is a meaningful Django REST Framework starter, not an empty scaffold. It has a central tenant registry and identity store, PostgreSQL database-per-tenant routing for project data, organization memberships and roles, invitation tokens, subscription and quota checks, audit events, JWT rotation/blacklisting, Celery, OpenAPI, container files, and PostgreSQL-focused tests.

That is a strong foundation for a demonstrator or an internal product-specific starting point. It is **not production-ready or commercially complete as a generic SaaS foundation**. In particular:

- Production settings can silently select SQLite and local Redis defaults if deployment variables are omitted.
- There is no automated migration/orchestration strategy for tenant databases after their initial provisioning, nor backup, restore, deprovisioning, or tenant credential isolation.
- Billing models and a provider protocol exist, but no payment provider, checkout, webhook endpoint, or verified event idempotency flow is implemented.
- There is no user registration, password recovery, email verification, or invitation delivery. Invitation tokens are returned to the API caller rather than emailed.
- Audit events are useful but best-effort: write failures are swallowed, and the log is neither complete nor tamper-resistant.
- The Compose/Nginx files are development-oriented; the included proxy is HTTP-only and no production infrastructure implementation is present.
- Current test evidence is encouraging, especially for PostgreSQL tenant isolation, but there are no release gates for coverage, dependency/container security, deployment readiness, or tenant database migration behavior at scale.

**No confirmed critical exploitable vulnerability was established by this read-only architecture audit.** The most important risks are fail-open deployment configuration, tenant database configuration mistakes, operational isolation/backup gaps, and missing commercial workflows. These should be addressed before onboarding paying customers.

## Priority key

- **Critical** — required before selling or operating this capability for customers.
- **High** — important production or isolation risk; address before production launch.
- **Medium** — significant reliability, maintainability, or product gap.
- **Low** — useful improvement, but not a release blocker by itself.

## 1. Project Architecture

**Current implementation:** A Django monolith using DRF, split into `tenants`, `projects`, and `subscriptions` apps. `config` owns settings, URL routing, ASGI/WSGI, and Celery configuration. Identity, organizations, subscriptions, and audit records live centrally; the example project app is routed to tenant databases. See [settings](./config/settings.py), [URL configuration](./config/urls.py), and the [tenant database router](./apps/tenants/db_router.py).

**What is working correctly:** App boundaries are understandable; central and tenant data are intentionally separated; tenant context is held in a `ContextVar` and reset by middleware; database routers enforce app-level migration separation; service functions centralize subscription rules.

**Missing functionality:** There is no declared extension/plugin contract, domain event layer, shared service interface for tenant-aware apps, or product-specific app template. The project is one example tenant app rather than a framework for adding arbitrary tenant-scoped domains.

**Potential bugs and architectural risks:** The router sends tenant-app ORM reads/writes to `DEFAULT_TENANT_ALIAS` when no context exists. API permissions currently protect the project endpoint, but future tasks, management commands, admin surfaces, or services can accidentally use the default alias. Django does not provide distributed atomic commits across the central and tenant databases; nested `transaction.atomic()` blocks do not make those databases one transaction.

**Scalability limitations:** The central database remains a dependency for membership, tenant resolution, subscription checks, and audit writes. Database-per-tenant adds connection, migration, backup, monitoring, and operational overhead that grows with tenant count.

**Flexibility limitations:** `TENANT_DATABASE_APPS` is hard-coded to `{"projects"}`; tenant and central model placement is configured in code; one tenant maps to one alias, with no shard/region/pool abstraction.

**Required improvements:** Define and test a tenant-aware app contract; make missing tenant context fail closed for tenant models; provide explicit tenant migration and operational commands; document transaction boundaries and use outbox/saga patterns where central and tenant writes must coordinate.

**Priority:** **High**

## 2. Authentication & Authorization

**Current implementation:** Django's default user model is used with custom `TenantJWTAuthentication`; access tokens last 15 minutes, refresh tokens rotate and are blacklisted, and token obtain/refresh endpoints have DRF scoped throttles. Project object permissions combine membership roles, Django model permissions, and ownership. Organization roles are Owner, Admin, Member, and Viewer.

**What is working correctly:** Authentication is applied globally by DRF; active membership is checked before tenant-scoped access; project querysets and object checks are tenant-aware; Viewer write attempts are rejected; delete permission is distinguished from change permission; tests cover token rotation, membership denial, and representative role boundaries.

**Missing functionality:** No public account registration, email verification, password reset/recovery, logout/revocation endpoint, MFA, SSO/SAML/OIDC, API keys, or account profile workflow is provided. User provisioning is left to Django admin or external code.

**Potential bugs and architectural risks:** The role model is application-specific and has no explicit permission matrix or policy abstraction for future resources. JWT bearer tokens remain usable until expiry unless the refresh-token blacklist mechanism applies; there is no user-wide access-token revocation strategy. Authentication throttles rely on cache behavior and should not be treated as the only brute-force control.

**Scalability limitations:** Membership checks query the central database for each authenticated tenant request; there is no cache invalidation strategy, session/device management, or centralized identity provider integration.

**Flexibility limitations:** No customer-configurable roles or permission bundles; no support for identity federation or custom authentication backends documented as an extension point.

**Required improvements:** Before broad customer onboarding, add account lifecycle endpoints, email ownership verification, password recovery, and a documented session/token revocation policy. Define role-to-action policy tests for every tenant-scoped endpoint. Add MFA/SSO according to the intended customer segment.

**Priority:** **High**

## 3. Multi-Tenant Architecture

**Current implementation:** Tenant records map a domain and slug to a database alias. Middleware selects tenant context using host or `X-Organization`; JWT authentication verifies membership and installs the selected database alias. The tenant context is cleared at request exit. Projects are the only tenant-routed app.

**What is working correctly:** Membership is checked centrally, unknown/inactive/unready tenants are rejected, tenant context uses `ContextVar` rather than a process-global variable, and PostgreSQL tests cover cross-tenant object access and concurrent request context isolation.

**Missing functionality:** No configurable tenant resolution backends beyond domain/header, custom-domain verification, tenant lifecycle/offboarding workflow, tenant suspension tooling, or tenant-wide export/delete workflow.

**Potential bugs and architectural risks:** `Tenant.database_alias` is not unique and is not prohibited from being `"default"`; a misconfigured tenant can therefore share the central database or another tenant's configured database. Preconfigured alias identity is not checked against the default or other tenant aliases. API process credentials can connect to every tenant database, so per-database storage does not isolate a compromised application process.

**Scalability limitations:** Tenant lookup is a central database query; no cache strategy or sharding is provided. One database per tenant increases connection pressure and per-tenant operations.

**Flexibility limitations:** Host/header selection is fixed; tenant storage cannot be assigned by region, shard, data residency policy, or deployment class. A custom domain cannot be safely activated through a verification workflow.

**Required improvements:** Enforce unique tenant database assignments and reject the default alias; validate configured database identity and engine at startup; add tenant lifecycle, domain verification, and operator actions; evaluate per-tenant database credentials or another isolation boundary for higher-assurance customers.

**Priority:** **High**

## 4. Database-per-Tenant Provisioning & Isolation

**Current implementation:** Tenant creation generates a random `tenant_<hex>` alias, registers a PostgreSQL database configuration derived from the central connection settings, creates the database via a configured admin URL, verifies ownership, runs migrations, and marks the organization ready only after provisioning and subscription setup. Transient connection failures have bounded retries. Existing preconfigured aliases are also supported.

**What is working correctly:** Database identifiers are generated and quoted; caller-supplied database credentials are rejected; alias format and generated-configuration checks exist; incomplete tenants remain inactive; provisioning retries preserve and reuse an owned database; PostgreSQL integration tests exercise database creation and isolation.

**Missing functionality:** No recurring tenant migration runner, tenant database backup/restore, offboarding/deletion, credential rotation, tenant restore test, orphan reconciliation, or capacity-aware placement. Provisioning runs synchronously in the organization-create HTTP request.

**Potential bugs and architectural risks:** A single runtime database identity is reused for every tenant database. A runtime compromise can reach all tenants. Existing configured aliases are trusted without proving they are distinct from the central database or each other. Tenant migrations after initial provisioning are explicitly a deployment responsibility; a code release can leave existing tenant schemas behind.

**Scalability limitations:** PostgreSQL database count, per-database connections, migration fan-out, backup inventory, and monitoring all grow with tenants. Dynamic aliases are registered in each application process; connection management is not pooled or tenant-capacity-aware. Synchronous creation/migration can exceed request and proxy timeouts.

**Flexibility limitations:** Provisioning assumes PostgreSQL, database names follow one pattern, ownership derives from the central database user, and there is no abstraction for managed database services, regional placement, schema tenancy, or a pool of database clusters.

**Required improvements:** Introduce a versioned tenant migration orchestrator with progress, retries, and release gating; add automated backups and restore drills; implement lifecycle and orphan-reconciliation tooling; move provisioning to a durable background workflow; document and enforce database identity/credential isolation.

**Priority:** **High**

## 5. Organization Management & RBAC

**Current implementation:** Authenticated users can create organizations; the creator is assigned Admin. Memberships have Owner/Admin/Member/Viewer roles. Members can be listed, role-edited, and removed. Invitations have hashed tokens, expiry, revoke/accept lifecycle, and email-match checks. The final Owner cannot be demoted or removed.

**What is working correctly:** Membership uniqueness is enforced; tenant-scoped member/invitation queries are scoped; Admins cannot modify Owners; only an Owner can assign an Owner when one exists; the final Owner safeguard and user-limit checks are present. Tests exercise role restrictions and invitation lifecycle.

**Missing functionality:** No organization profile/settings API, ownership recovery workflow, audit-visible organization lifecycle, invite email delivery, invitation resend workflow, or self-service tenant deletion. Invite acceptance requires an already-created user account.

**Potential bugs and architectural risks:** New organizations start with an Admin, not an Owner, so the intended owner model is not established at creation; the current role-edit logic permits an Admin to promote a member to Owner when no Owner exists. Role transfer/removal checks are not performed under a lock, so concurrent requests can race around the last-owner rule. Pending invitations can be created beyond the user quota and only fail when accepted.

**Scalability limitations:** Member and invite operations use central relational queries; there is no bulk import or identity synchronization for enterprise tenants.

**Flexibility limitations:** Roles are fixed enums and not customer-extensible; there is no resource-level/custom permission mapping or organization policy configuration.

**Required improvements:** Make the creator Owner or define a deliberate owner bootstrap flow; serialize owner-count and role transitions; make invite creation quota-aware and transactional; add owner recovery and organization lifecycle workflows; publish a role/action matrix.

**Priority:** **High**

## 6. Subscription & Billing

**Current implementation:** Central `Plan` and one-to-one `Subscription` records include prices, intervals, status, trial/period dates, cancellation flags, and provider identifiers. Plans are seeded by migration; subscription reads and cancellation endpoints are provided. A `PaymentProvider` protocol and verified-event service boundary exist.

**What is working correctly:** Subscription state is centralized; subscription and project-write paths use row locks for relevant checks; cancellation and expiry logic are tested; the service refuses to apply an event that is not represented by the expected verified-event type or does not match the subscription reference.

**Missing functionality:** No payment gateway implementation, checkout endpoint, webhook endpoint/signature verifier, webhook event store, provider event idempotency, invoice/receipt/tax handling, payment method management, upgrade/downgrade flow, proration, dunning, refunds, or reconciliation. Provider-managed cancellation is rejected rather than sent to a provider. The provider event's `event_id` is not used for deduplication.

**Potential bugs and architectural risks:** The presence of provider abstractions can be mistaken for working billing integration. Subscription state can currently be changed through admin/manual code, with no source-of-truth reconciliation or immutable billing history. Project reads/updates/deletes do not check entitlement state; only project creation enforces the project limit and active subscription.

**Scalability limitations:** Expiry processing scans and locks all due subscriptions in one transaction; large batches may hold locks and increase central database contention. No event-driven billing processing or reconciliation job exists.

**Flexibility limitations:** One subscription per tenant and one currency/plan model are assumed; no add-ons, seat-based tiers, metered billing, negotiated contracts, or multiple provider adapters are implemented.

**Required improvements:** Treat payment collection as unimplemented. Before charging customers, implement and test provider checkout, signed webhook verification, persistent/idempotent event processing, reconciliation, cancellation semantics, audit/history, and customer-facing billing workflows. Decide and document what a past-due/canceled tenant may still read or change.

**Priority:** **Critical** for a paid commercial SaaS product; **High** for an internal/free foundation.

## 7. Usage Tracking & Quota Enforcement

**Current implementation:** Usage is computed on demand from central membership count and tenant project count. `user_limit` and JSON `usage_limits["projects"]` drive enforcement. Project creation and membership creation have locking intended to avoid concurrent limit overruns.

**What is working correctly:** Quotas are configurable per plan, `null` represents unlimited limits, usage is scoped to the selected tenant, and PostgreSQL concurrency tests cover project quota enforcement. User and project remaining counts are returned through an API.

**Missing functionality:** No durable usage ledger, time-windowed metering, usage event ingestion, historical reports, alerts, overage billing, export, or generic quota enforcement for future resource types.

**Potential bugs and architectural risks:** JSON limits are only interpreted for projects; arbitrary keys in plan configuration do not automatically enforce anything. Usage endpoint requires an active entitlement, so customers may be unable to inspect usage after subscription expiry. Existing project listing and mutation remain available after subscription state changes.

**Scalability limitations:** Usage counts perform full `COUNT(*)` queries against memberships and tenant projects; response cost grows with data volume. No pre-aggregates, caching, or asynchronous rollups exist.

**Flexibility limitations:** Quota logic is hard-coded separately for users and projects; there is no reusable quota registry or policy for soft limits, grace periods, or overages.

**Required improvements:** Define a typed quota/usage registry, separate measurement from enforcement, add indexed or aggregated usage for large tenants, and specify entitlement behavior for all CRUD actions and past-due states. Add tests for plan changes and concurrent membership/invitation acceptance.

**Priority:** **High**

## 8. Celery & Background Jobs

**Current implementation:** Celery discovers tasks from installed apps and uses Redis as broker and result backend. Beat schedules hourly subscription expiry. The expiry task retries database operational failures with backoff/jitter and closes old Django connections; an example task is included.

**What is working correctly:** Task discovery and Beat configuration are present; connection hygiene and bounded retry behavior are tested; Compose defines API, worker, and Beat services.

**Missing functionality:** No durable task monitoring, worker health/readiness endpoint, queue strategy, dead-letter handling, scheduled-task ownership/leader strategy, task administration UI, or operational runbook. No substantive background workflow for notifications, provisioning, or billing exists.

**Potential bugs and architectural risks:** The expiry task locks and updates all due subscriptions in one transaction, which may become long-running. No explicit idempotency or late acknowledgement policy is configured. Broker and result backend default to local Redis even outside debug mode if environment variables are omitted.

**Scalability limitations:** All tasks share one Redis URL/queue; there is no workload isolation, backpressure policy, concurrency sizing, or measured resource limits.

**Flexibility limitations:** No task routing by tenant, priority, or workload; tasks have no shared tenant context contract.

**Required improvements:** Require explicit production Redis configuration; add task/queue observability and alerting; make expiry work bounded/batched; define retry, idempotency, timeout, and failure handling conventions before adding business-critical tasks.

**Priority:** **Medium**

## 9. Notifications

**Current implementation:** Invitation creation returns a raw invite token in the response; the token is hashed in storage. There is no notification app or visible call to Django email/send-mail APIs. Email settings are not configured in project settings.

**What is working correctly:** Invitation tokens are random, single-use, time-limited, and stored as a SHA-256 hash; acceptance checks the authenticated user's email.

**Missing functionality:** No invitation email delivery, verification/password-reset email, billing notification, in-app notification, templates, delivery provider, bounce handling, retry queue, or notification preferences.

**Potential bugs and architectural risks:** API callers must handle and deliver raw invitation tokens themselves; a caller that logs or exposes the response can leak a valid invitation. The end-to-end script's notification check only inspects whether an email backend setting exists; it does not verify a delivered message or a notification implementation.

**Scalability limitations:** No asynchronous delivery, provider throttling, retry, or delivery observability.

**Flexibility limitations:** No provider adapter, templating/localization framework, or tenant branding controls.

**Required improvements:** Implement a notification service/provider interface; send invitations from a durable background task; keep raw tokens out of routine response payloads unless explicitly designing a one-time operator flow; add delivery tests using an in-memory backend and provider contract tests.

**Priority:** **High**

## 10. Audit Logs

**Current implementation:** Central `AuditLog` rows capture tenant, actor, action, resource, metadata, IP, and timestamp. Events are emitted for invitation, membership, and project lifecycle operations. Read access is tenant-scoped and limited to organization admins/owners.

**What is working correctly:** Tenant scoping and indexes exist; common sensitive metadata keys are stripped; project and invitation actions have tests; actor deletion preserves log rows by setting actor to null.

**Missing functionality:** No audit events for organization creation, subscription/billing changes, authentication/security events, admin changes, provisioning outcomes, or many configuration changes. There is no retention/export policy, immutable archive, compliance report, or integrity verification.

**Potential bugs and architectural risks:** `log_audit_event` catches every exception and returns `None`, so a business mutation can succeed without its required audit record. The failure is only logged, and the logged exception string may expose internal details. Sensitive-key filtering is top-level only; nested dictionaries are passed through. Forwarded client IP is trusted from `X-Forwarded-For` without an application-level trusted-proxy boundary. Audit rows cascade when a tenant is deleted.

**Scalability limitations:** All audit writes and queries share the central database. No retention, partitioning, archival, or high-volume export exists.

**Flexibility limitations:** Action values are free-form strings and there is no standard event schema, versioning, or external SIEM integration.

**Required improvements:** Decide which events are mandatory and make their persistence part of the operation's transaction or a durable outbox. Recursively redact sensitive fields; trust forwarded addresses only behind a configured proxy; define retention/immutability/export and event schema policies.

**Priority:** **High** where audit evidence is a customer/compliance promise; otherwise **Medium**.

## 11. API Design

**Current implementation:** DRF APIs provide organization, member, invitation, project, plan, subscription, usage, cancellation, health, and JWT endpoints. OpenAPI, Swagger, and ReDoc are configured. Pagination, filtering, and ordering are globally configured.

**What is working correctly:** Serializers constrain writable fields; project owner is read-only; the project route uses a viewset; several endpoints have explicit permissions; schema generation is included.

**Missing functionality:** No versioned API path, compatibility/deprecation policy, public API error contract, idempotency key support, request correlation ID, webhooks, client SDK, CORS policy, or documented API changelog. There is no registration or password reset API.

**Potential bugs and architectural risks:** Project list filtering includes `owner`, exposing an owner filter but not an explicit tenant ownership model in the API contract. Organization/invitation/subscription behavior depends on an `X-Organization` header or tenant host that clients must understand. The project CRUD path remains usable for reads/updates/deletes after entitlement loss.

**Scalability limitations:** Default page-number pagination is fixed globally; no cursor pagination or per-endpoint query budget is defined. There are no explicit API-wide rate limits beyond selected authentication, organization-create, and subscription-read scopes.

**Flexibility limitations:** API representation and versioning are coupled to current model serializers; no extension mechanism for product-specific endpoints or field policies is documented.

**Required improvements:** Establish `/api/v1/`, stable error and pagination conventions, request IDs, idempotency for provisioning/billing actions, and a permission/entitlement matrix. Add rate controls to invitation and other abuse-sensitive endpoints; document tenant selection and host behavior in generated API docs.

**Priority:** **Medium**

## 12. Security

**Current implementation:** `DEBUG` defaults off; `SECRET_KEY` is required and production enforces a minimum length; explicit non-wildcard hosts are required in production; HTTPS/HSTS/proxy settings are configurable; cookies are secure outside debug mode; JWT is used; auth routes have DRF throttles; Nginx adds an auth rate limit.

**What is working correctly:** Several historical findings documented in [SECURITY_REVIEW.md](./SECURITY_REVIEW.md) have regression tests, including JWT rotation, tenant isolation, project permission separation, health handling, and rejecting `ALLOW_DEFAULT_TENANT` in production.

**Missing functionality:** No MFA/SSO, dependency vulnerability scanning, container/image scanning, secret-manager integration, security headers at the bundled proxy, formal threat model, incident runbook, or penetration-test evidence. Production deployment does not require HTTPS/HSTS settings at startup.

**Potential bugs and architectural risks:** `DATABASE_URL` defaults to a local SQLite file even when `DEBUG=false`, and Redis/cache/Celery URLs fall back to localhost; a partly configured production deployment can start with unintended local services. The `DJANGO_ALLOWED_HOSTS` check tests whether the environment variable exists, not whether parsing yields at least one valid host. TLS redirect and HSTS default off in production. Audit client IP trusts forwarded headers. The development Compose file exposes PostgreSQL and Redis ports and uses development credentials; it must not be treated as a production deployment.

**Scalability limitations:** DRF throttling relies on a shared Redis cache in production, but cache configuration is not mandatory and DRF throttling is not a robust substitute for edge abuse controls.

**Flexibility limitations:** Security policy is a collection of environment variables with limited semantic validation; there are no separate local/test/staging/production settings modules or typed configuration validation.

**Required improvements:** Fail startup outside debug if PostgreSQL, Redis, explicit nonempty hosts, and intended TLS/proxy configuration are not present. Add secret management, dependency/container scans, and security headers at a trusted TLS ingress. Restrict production network access and audit trusted-proxy settings. Review and test token/session revocation and endpoint rate limits.

**Priority:** **High**

## 13. Database Performance & Scalability

**Current implementation:** PostgreSQL is supported through `dj-database-url`; persistent connections use `CONN_MAX_AGE=60` with health checks. Tenant project owner, membership uniqueness, audit event fields, and invitation status/expiry have indexes. Tests exercise PostgreSQL concurrency and isolation.

**What is working correctly:** PostgreSQL is exercised by integration tests rather than only SQLite; subscription/project quota checks use locks; common tenant and audit query patterns have indexes.

**Missing functionality:** No PgBouncer/pool configuration, query-performance monitoring, slow-query alerting, statement timeout policy, read replicas, backup/restore automation, or capacity/load tests. No automated migration fan-out exists for tenant databases.

**Potential bugs and architectural risks:** Full row counts back quota checks; database-per-tenant connections share one runtime identity; no alias uniqueness constraint prevents multiple tenants pointing to one DB. There is no distributed transaction across databases, and no recovery workflow for partial cross-database business operations.

**Scalability limitations:** Central tenant, user, membership, subscription, and audit tables are a potential shared bottleneck. Per-tenant database count multiplies connection and operational overhead. No tenant placement or sharding strategy exists.

**Flexibility limitations:** Database engine and provisioning are PostgreSQL-centric; connection and routing strategy are static; no tiered storage or regional database selection exists.

**Required improvements:** Establish query and connection budgets; introduce pooling where measured; add database metrics and slow-query review; enforce alias uniqueness; build migration/backup/restore automation; load-test central and tenant paths with realistic tenant counts and data sizes.

**Priority:** **High**

## 14. Docker & Deployment

**Current implementation:** A Python 3.13 slim image installs the package, collects static assets, and runs Gunicorn as a non-root user. Compose defines API, PostgreSQL, Redis, Celery worker/Beat, and optional Nginx. The README correctly describes the bundled Nginx proxy as HTTP-only.

**What is working correctly:** The image is small, runs non-root, and has a clear Gunicorn command; Compose waits for database/Redis health before API start; the API port is bound to localhost in Compose; staging environment examples explain secrets and HTTPS responsibilities.

**Missing functionality:** No production TLS ingress, deployment manifests, Terraform resources, Kubernetes/Helm setup, secret-manager integration, app healthcheck, resource limits, restart policy, rolling deployment/migration job, or release rollback procedure. `infra/terraform/README.md` is guidance only.

**Potential bugs and architectural risks:** The API container runs central `migrate` at application startup, which is unsafe as a general multi-replica release strategy. Tenant databases are not migrated on application release. Compose uses a shared `.env`, simple database credentials, and publicly bound database/Redis ports; it is development-only. Nginx terminates no TLS.

**Scalability limitations:** Static Gunicorn worker count and timeout are fixed; there are no resource limits, autoscaling rules, graceful readiness probes, or graceful tenant migration capacity controls.

**Flexibility limitations:** One Docker/Compose topology and fixed service names are assumed; deployment platform and infrastructure are left to the consumer.

**Required improvements:** Separate migration jobs from web startup; provide production deployment examples for a supported target; add health/readiness checks, resource sizing guidance, TLS, secret handling, backups, rolling/rollback strategy, and a non-root/read-only container hardening review.

**Priority:** **High**

## 15. Testing & CI/CD

**Current implementation:** Pytest/pytest-django tests cover core app behavior; PostgreSQL-only integration tests cover tenant isolation/provisioning/concurrency; GitHub Actions starts PostgreSQL and Redis and asserts required PostgreSQL tests ran. Ruff is run in CI.

**What is working correctly:** Test reports document 72 passed/12 PostgreSQL skips in a SQLite run and a PostgreSQL run with the tenant-specific cases executed; the CI assertion prevents those required cases from silently skipping. There are tests for role, invitation, quota, security settings, and health behavior.

**Missing functionality:** No deployment workflow, coverage threshold, `manage.py check`/migration consistency gate in CI, dependency or container scans, image build test, load test, restore test, or automated staging smoke-test execution. Notification and payment provider behavior have no real integration tests because implementations are absent.

**Potential bugs and architectural risks:** Local test skips are expected for PostgreSQL cases; the CI guard compensates for them in CI, but contributors can mistake SQLite success for production database confidence. The E2E script is a custom runner, not a conventional pytest suite; some of its checks are shallow (for example the notification check only looks for an email backend setting).

**Scalability limitations:** No load, soak, tenant-count, connection exhaustion, or large audit/expiry-batch tests.

**Flexibility limitations:** CI is tied to one Python/PostgreSQL version and one GitHub Actions provider; no supported version matrix is declared.

**Required improvements:** Add CI gates for Django checks, migration drift, coverage, dependency/image security, and Docker build; run staging smoke tests against deployment; add failure/restore/load testing. Keep PostgreSQL-specific tests mandatory and report the exact integration results.

**Priority:** **High**

## 16. Documentation & Developer Experience

**Current implementation:** README includes setup, API inventory, tenant selection, provisioning, plans, deployment caveats, and PostgreSQL testing instructions. `.env.example` and `.env.staging.example` are present. OpenAPI docs and operational/status reports exist.

**What is working correctly:** The documentation clearly warns that the included proxy is not TLS-enabled and that tenant database backups/migrations remain operator responsibilities. The `.env` file is git-ignored; local dotenv loading is opt-in.

**Missing functionality:** No license file, contribution guide, changelog/release policy, supported deployment guide, troubleshooting FAQ, tenant migration/backup playbook, disaster recovery instructions, or user-facing account/billing workflow documentation. There is no clean one-command local setup outside Docker.

**Potential bugs and architectural risks:** README's quick start asks users to copy `.env.example`, while native Python settings do not load `.env` unless explicitly opted in; a developer may still need to export variables in the shell. Documentation describes existing test results, but those reports are dated and should not be confused with a fresh release validation.

**Scalability limitations:** No guidance for choosing tenant database-per-tenant versus shared-schema architecture at different tenant counts or for sizing Redis/PostgreSQL/Gunicorn.

**Flexibility limitations:** No documented recipe for adding a tenant app, custom user model, billing provider, notification provider, or deployment adapter.

**Required improvements:** Add a license and third-party notices before commercial distribution; provide a tested native quick start, deployment and operational runbooks, extension tutorials, compatibility policy, and release checklist. Keep audit/test documents dated and tied to CI evidence.

**Priority:** **Medium**

## 17. Configuration & Extensibility

**Current implementation:** Environment variables configure secret, debug, hosts, database URLs, tenant databases, Redis/cache, domain suffix, HTTPS, and logging. Plans and limits are editable in Django admin. A payment-provider protocol is defined.

**What is working correctly:** Sensitive deployment values are externalized; dotenv loading is opt-in; production secret/host/default-tenant checks exist; plan pricing and current quota values can be edited without a migration.

**Missing functionality:** No validated settings schema, settings profiles, application-level feature flags, plugin registry, custom role support, billing-provider implementation, notification adapter, or data migration extensibility contract.

**Potential bugs and architectural risks:** Important settings have permissive localhost/SQLite defaults outside debug mode; parsing checks are incomplete for allowed hosts, database roles, and tenant alias collisions. A deployment can appear to start successfully with inappropriate production defaults.

**Scalability limitations:** Static alias inheritance and one Redis endpoint do not support region-aware or tenant-tiered infrastructure. No secret rotation or dynamic configuration reload behavior is specified.

**Flexibility limitations:** Tenant app routing, quota categories, supported database engine, user model, and proxy behavior require code changes or are fixed by current assumptions. Admin-editable plan data is not a substitute for provider-specific price synchronization or migrations.

**Required improvements:** Add typed configuration validation with explicit production requirements; document supported extension seams; make tenant routing and quota capabilities explicit rather than implicit; provide provider adapter contracts with conformance tests.

**Priority:** **High**

## A. Overall architecture assessment

**Assessment: a well-developed starter monolith with credible tenant-isolation work, but the infrastructure and product boundaries are not yet a production SaaS platform.**

The central-registry/per-tenant-database design is understandable and has better-than-basic tests for host/header resolution, membership denial, PostgreSQL routing, and concurrent context isolation. It is particularly suitable as a learning base or for a product with a modest number of tenants and a strong PostgreSQL operations team.

The biggest architectural decision is database-per-tenant. It gives useful blast-radius and data-management properties, but a shared runtime credential still grants the application access to every tenant database. The design also imposes substantial migration, connection, backup, provisioning, and monitoring work that is not automated here. This approach should not be marketed as intrinsically secure isolation without explaining those boundaries.

The code is intentionally an example product rather than a configurable SaaS kernel: only Projects are tenant-routed, only project/user limits are enforced, roles are fixed, and integrations are interfaces or absent. That is a reasonable starting scope, but it does not yet satisfy a premium foundation's broad extensibility claim.

## B. Production readiness assessment

**Assessment: not production-ready as delivered.** The repository contains good production-minded controls and useful PostgreSQL test evidence, but an operator must currently supply major production guarantees manually.

Do not treat `DEBUG=false` alone as sufficient. Production startup should fail if a production database, Redis, nonempty host list, expected HTTPS/proxy policy, or other mandatory dependency is missing. Deployment must separately provide TLS ingress, secret management, tenant DB migration and backups, monitoring/alerting, and recovery procedures. Existing report documents state that Docker runtime, live Redis worker execution, and production ingress still need deployment verification.

## C. Commercial product readiness assessment

**Assessment: not ready to sell as a complete premium SaaS foundation.** It can be positioned as a developer starter or an early technical foundation with an explicit feature/support boundary, but not as a turnkey paid subscription platform.

The largest customer-facing omissions are account lifecycle, email delivery, actual billing, dependable audit evidence, operations, and a license/distribution policy. Before claiming commercial readiness, also establish support/security response procedures and a documented compatibility/release policy.

## D. Missing features required before selling

For a product sold as a production SaaS foundation, the following are release blockers or must be explicitly excluded from the product promise:

1. **Production configuration guardrails:** reject SQLite/local Redis and empty/invalid hosts outside development; specify and verify TLS and trusted-proxy behavior.
2. **Tenant operations:** migrate all tenant databases on release; backup/restore and test restoration; offboard tenants safely; reconcile partial/orphaned provisioning; enforce unique, non-default tenant database assignments.
3. **Account lifecycle:** registration or a documented identity-provider integration, email verification, password recovery, token/session revocation, and an owner bootstrap/recovery workflow.
4. **Billing, if subscriptions are marketed:** live provider adapter, checkout, signature-verified webhooks, event deduplication, reconciliation, customer billing endpoints, and tests. Otherwise label billing as a local entitlement demo only.
5. **Notifications:** deliver invitations and lifecycle messages reliably; test delivery and retry behavior.
6. **Security and operations:** secret management, TLS ingress, dependency/container scanning, monitoring and alerting, incident response, and a tested disaster-recovery path.
7. **Audit guarantees:** define required event coverage, failure semantics, retention, export, and tamper resistance; do not silently treat best-effort records as compliance-grade.
8. **Commercial packaging:** choose and include a license, third-party notices, supported-version policy, release/changelog process, installation documentation, and clear feature/support commitments.

MFA/SSO, custom roles, metered billing, and multiple cloud deployment targets may be optional product tiers, depending on the intended customer market. They should not be implied as present.

## E. Prioritized implementation roadmap

### Phase 0 — Define the product boundary and release contract

1. Decide whether this is a starter kit, a self-hosted commercial product, or an operated SaaS platform.
2. Document supported Python/Django/PostgreSQL versions, deployment target(s), tenant-count assumptions, and whether billing/notifications are included.
3. Select a license and create a release/security support policy.

### Phase 1 — Close production configuration and tenant isolation gaps

1. Make production settings fail closed for database, Redis, valid hosts, and selected TLS/proxy policy.
2. Enforce database alias uniqueness and prohibit default/duplicate physical databases for tenants; test unsafe configuration rejection.
3. Define runtime/provisioner database privileges and reduce credential blast radius where practical.
4. Put TLS ingress, secret delivery, network boundaries, health/readiness probes, and container runtime controls in a supported deployment profile.

### Phase 2 — Build tenant lifecycle operations

1. Add durable asynchronous provisioning with visible state, retries, idempotency, and reconciliation.
2. Implement tenant schema migration orchestration for all existing tenant databases and release gates for partial failures.
3. Add tenant backup, restore, deletion/offboarding, credential rotation, and restore-drill procedures.
4. Load-test connection behavior, tenant lookup, quota operations, provisioning, and migration batches at realistic scale.

### Phase 3 — Complete customer identity and organization workflows

1. Add account registration/invitation onboarding, email verification, password recovery, logout/revocation, and owner recovery.
2. Establish an explicit role/action matrix; create the initial organization owner; lock owner-transfer invariants; enforce invitation capacity rules.
3. Deliver invitations and system messages through an async notification provider with retries and delivery observability.

### Phase 4 — Turn entitlement models into a commercial billing capability

1. Implement provider checkout, signed webhook verification, persistent event IDs/idempotency, reconciliation, and cancellation behavior.
2. Define plan changes, trials, grace periods, past-due access, overage policy, receipts, and customer-facing billing operations.
3. Make entitlement enforcement consistent across reads, writes, invitations, and future tenant resources; add usage aggregation only where needed.

### Phase 5 — Operational assurance and productization

1. Expand audit coverage and define durable failure/retention/export semantics.
2. Add monitoring, error reporting, task/queue dashboards, dependency/container scans, and security response runbooks.
3. Add CI gates for Django checks, migration drift, coverage, container builds, and staged smoke tests; keep PostgreSQL integration tests mandatory.
4. Publish installation, extension, upgrade, backup/restore, and deployment documentation with a clean first-run path.

## Evidence and limits

The repository's supplied test and security reports describe passing local and live PostgreSQL checks dated 2026-10-30, including 72 passing/12 skipped in the SQLite suite and PostgreSQL-specific cases run without skips. Those are repository-provided results, not a fresh execution in this audit. The `.env` contents were not inspected. No existing code or configuration was changed.
