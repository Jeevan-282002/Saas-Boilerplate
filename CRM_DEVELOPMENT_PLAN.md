# SaaSForge General-Purpose CRM — 10-Phase Development Plan

> **Architecture Foundation:** Built natively on SaaSForge (`Django 5.2 LTS`, `DRF`, `PostgreSQL 17 Database-per-Tenant`, `Redis 7`, `Celery + Beat`, `JWT`, `RBAC`, `QuotaRegistry`, `AuditLog`, `OutboxEvent`, `drf-spectacular`).
> **Frontend Stack:** Existing Django Templates + Vendored Tailwind CSS + FontAwesome 6 + Modular Vanilla JS SPA Portal (`/crm/` alongside preserved TaskFlow `/` portal).

## Execution Status Tracker

| Phase | Title | Status | Verification Summary |
|---|---|---|---|
| Prompt 1 | Architecture Analysis & CRM Planning | Done | Workspace cleaned, `manage.py check`, `ruff check`, and 15 baseline tests passed |
| Prompt 2 | CRM Backend Foundation | Done | `apps.crm`, RBAC, Quotas, Audit, Settings (`7 passed`, `ruff` clean) |
| Prompt 3 | Contacts, Companies and Leads | Done | `Company`, `Contact` CRM link, `Lead`, conversion (`11 passed`, `ruff` clean) |
| Prompt 4 | Sales, Deals and Pipeline Management | Done | Stages, Deals, Kanban, Move-Stage (`11 passed`, `ruff` pending 1-line wrap fixed) |
| Prompt 5 | Activities, Tasks, Reminders and Notes | Done | Activities, Tasks, Notes, Timeline, Celery Reminders (`13 passed`, `ruff` clean) |
| Prompt 6 | Custom Fields, Import/Export, Reports & Analytics | Done | Custom fields validation, sanitized CSV I/O, dashboard, reports (`ruff` + `16 CRM tests` clean) |
| Prompt 7 | Complete CRM Frontend | Done | `/crm/` responsive portal, Kanban, Drawer, `test_foundation` passed |
| Prompt 8 | Frontend-Backend Integration & Advanced UI | Done | Reports charts, Custom Fields UI, CSV Wizard, Team/Billing/Audit (`10 passed`) |
| Prompt 9 | Complete Testing, Security & Validation | Done | Isolation, RBAC, N+1, `156` core/CRM + `17` projects tests, E2E |
| Prompt 10 | Production Readiness & Final Audit | Done | `check`, migrations, `collectstatic`, multi-DB, README, `CRM_FINAL_REPORT.md` |

---

## Prompt 1: Architecture Analysis & CRM Planning

### Status: `[x] Completed` — Verified with `manage.py check` (0 issues), `ruff check apps config` (all passed), and baseline tests (15 passed in 6.36s).

### Development Objectives
Verify every architectural boundary of the existing SaaSForge foundation, lock the exact schema/routing/RBAC/quota/UI design decisions, confirm zero regressions on existing foundation tests, and establish the implementation baseline for `apps.crm`.

### Exact Backend & Infrastructure Requirements
1. Confirm `config/settings.py` database routing rules:
   - Central database (`default`) holds `auth.User`, `tenants.Tenant`, `tenants.Membership`, `tenants.Invitation`, `tenants.AuditLog`, `subscriptions.Plan`, `subscriptions.Subscription`, `subscriptions.WebhookEvent`, and `common.OutboxEvent`.
   - Tenant databases (`TENANT_DATABASE_APPS`) hold tenant-isolated operational apps (`projects`, `contacts`, `crm`).
   - Tenant-scoped models MUST NEVER declare `ForeignKey` to `auth.User` or `tenants.Tenant`; store central entity references as `BigIntegerField(db_index=True)` (`owner_id`, `assigned_to_id`, `author_id`) and resolve user metadata via `User.objects.using("default")`.
   - Cross-app ForeignKeys between `apps.crm` and `apps.contacts` are permitted because both app labels reside in `TENANT_DATABASE_APPS` (`TenantDatabaseRouter.allow_relation` returns `True`).
2. Confirm URL & Middleware routing (`apps/tenants/middleware.py`, `config/urls.py`):
   - HTML shell paths (`/`, `/dashboard/`, `/crm/`) are central/unscoped entrypoints returning static/template portals without requiring `X-Organization` on `GET /crm/`.
   - All `/api/crm/*` and `/api/contacts/*` routes require `X-Organization` (or tenant domain), active `Tenant` with `provisioning_status == READY`, active `Membership`, and route queries exclusively to the tenant's PostgreSQL database alias via `TenantDatabaseRouter` + `get_tenant_alias()`.
3. Confirm preservation of existing SaaSForge features:
   - Keep TaskFlow (`/` and `/dashboard/`, `/api/projects/`, `/api/tasks/`) and legacy `/api/contacts/` contracts (including `ContactsAppTests` assertions on `Contact` quota and `VIEWER` read-only blocks) 100% functional.
   - Expose `/crm/` as the dedicated commercial CRM SPA portal with prominent bi-directional navigation from `/` (`dashboard.html`).

### Automated Testing & Baseline Verification Requirements
- Run baseline checks:
  - `ruff check apps/common apps/contacts apps/projects apps/subscriptions apps/tenants config`
  - `pytest apps/common apps/contacts apps/projects/tests.py apps/subscriptions/test_quota.py`
  - Confirm `manage.py check` passes cleanly.

### Acceptance Criteria
- Clean workspace without leftover temporary/video artifacts.
- Architecture map and compatibility boundaries documented and verified against live source code and tests.
- All baseline tests pass before any CRM code edits begin.

### Commands to Run for Verification
```powershell
.venv\Scripts\python.exe manage.py check
.venv\Scripts\python.exe -m pytest apps/common apps/contacts apps/subscriptions/test_quota.py -q
```

---

## Prompt 2: CRM Backend Foundation

### Status: `[x] Completed` — Verified `apps/crm/migrations/0001_initial.py`, 7 tests passed (`test_foundation.py` + `apps/contacts`), and `ruff check` clean.

### Development Objectives
Create the core `apps.crm` Django application wired cleanly into SaaSForge's multi-tenant router, RBAC system, quota engine, audit logger, outbox/Celery infrastructure, and tenant-level CRM configuration settings.

### Exact Backend Implementation Requirements
1. **App & Settings Integration (`apps/crm/`):**
   - Create `apps/crm/__init__.py`, `apps.py`, `models.py`, `permissions.py`, `serializers.py`, `services.py`, `views.py`, `urls.py`, `admin.py`, `tasks.py`, and initial migrations.
   - Register `"apps.crm"` inside `DEMO_SAAS_APPS` in `config/settings.py` so `crm` is automatically included in `INSTALLED_APPS` and `TENANT_DATABASE_APPS` (while preserving `DJANGO_ENABLE_DEMO_APPS=false` foundation-only mode).
   - Mount `/api/crm/` -> `include("apps.crm.urls")` in `config/urls.py` alongside `CrmPortalView` at `/crm/`.
   - Keep `apps/tenants/middleware.py` treating `/crm/` as a frontend page route (`central_path`), while `/api/crm/*` runs full tenant resolution.
2. **Database Models (Tenant DB):**
   - `CRMSetting`: Singleton-per-tenant configuration stored in the tenant DB (`default_currency` max_length 3 default `"USD"`, `fiscal_year_start_month` 1–12 default `1`, `enable_duplicate_email_check` Boolean default `True`, `auto_create_company_on_lead_convert` Boolean default `True`, `default_lead_source` CharField default `"website"`, `stale_deal_days` PositiveIntegerField default `30`, `updated_by_id` BigIntegerField null=True, `created_at`, `updated_at`).
3. **RBAC & Tenant Permissions (`apps/crm/permissions.py`):**
   - Reuse `apps.tenants.models.Membership`, `Tenant`, and `get_current_membership`.
   - Implement DRF permission classes:
     - `CRMResourcePermission`: Requires authenticated user, active `READY` tenant, valid `Membership`. Blocks `VIEWER` on unsafe HTTP methods (`POST`, `PUT`, `PATCH`, `DELETE`) with `403 PermissionDenied`. Grants `MEMBER`, `ADMIN`, `OWNER` CRUD access on operational CRM entities.
     - `CRMAdminPermission`: Allows `SAFE_METHODS` for all org members (`VIEWER`/`MEMBER`/`ADMIN`/`OWNER`), restricts mutations (`POST`/`PUT`/`PATCH`/`DELETE`) exclusively to `ADMIN` and `OWNER` (used for `PipelineStage`, `CustomFieldDefinition`, `CRMSetting`, bulk management).
   - Implement helper `validate_org_member_id(tenant, user_id)` verifying any assigned `owner_id`/`assigned_to_id` belongs to an active `Membership` on the current `Tenant` (`ValidationError` on spoofed cross-tenant user IDs).
4. **Quota & Audit Integration (`apps/crm/apps.py`, `apps/subscriptions/quota.py`):**
   - Register CRM resource counters in `CrmConfig.ready()` via `quota_registry.register(...)` for `"companies"`, `"leads"`, and `"deals"` (reading from `tenant_database`, reusing existing `"contacts"` registration from `apps.contacts`).
   - Add helper `enforce_crm_quota(tenant, resource_name)` checking subscription status and invoking `quota_registry.enforce`.
   - Use `apps.tenants.audit.log_audit_event` with consistent action names (`crm.company.created`, `crm.lead.converted`, `crm.deal.stage_changed`, `crm.settings.updated`, etc.).
5. **Central User Lookup & Base Mixins (`apps/crm/serializers.py`):**
   - Provide `CentralUserResolverMixin` to resolve `owner_id`, `assigned_to_id`, `author_id` into lightweight `{id, username, email, full_name}` dicts using a single batched `User.objects.using("default").in_bulk(...)` lookup (zero N+1 queries).
6. **Tenant Bootstrap Helper (`apps/crm/services.py`):**
   - Idempotent `ensure_crm_settings(tenant_db)` returning the singleton `CRMSetting` safely.

### API Endpoints & Expected Behavior
- `GET /api/crm/settings/` -> Returns active tenant's `CRMSetting` (auto-initialized idempotently if missing). Accessible to all org members.
- `PATCH /api/crm/settings/` -> Updates settings (`ADMIN`/`OWNER` only, `403` for `MEMBER`/`VIEWER`), validates `fiscal_year_start_month` (`1..12`), `stale_deal_days` (`>=1`), 3-char uppercase `default_currency`, writes `AuditLog`.
- `GET /crm/` -> Returns `200 OK` HTML entry view (implemented in full in Prompt 7; placeholder template in Prompt 2).

### Tenant Isolation, Security & Testing Requirements
- Verify `crm` tables migrate ONLY to tenant databases when `ALLOW_DEFAULT_TENANT=False`, and migrate cleanly in multi-DB test setup.
- Write `apps/crm/test_foundation.py` verifying:
  - Unauthenticated access -> `401`.
  - Non-member `X-Organization` -> `403`.
  - `VIEWER` cannot `PATCH /api/crm/settings/`.
  - `MEMBER` can read settings (`200`) but cannot `PATCH /api/crm/settings/` (`403`).
  - `ADMIN` / `OWNER` can `PATCH /api/crm/settings/` (`200`) and `AuditLog` is created in central DB.
  - `quota_registry` counts `companies`, `leads`, `deals` isolated to `tenant_database`.

### Acceptance Criteria
- `apps.crm` installed, routed cleanly, migrations generated and verified.
- Settings endpoint, RBAC classes, quota hooks, member-ID validation helper, and foundation tests all pass with zero `ruff` issues.

### Commands to Run for Verification
```powershell
.venv\Scripts\python.exe manage.py makemigrations --check --dry-run
.venv\Scripts\python.exe -m pytest apps/crm/test_foundation.py -v
.venv\Scripts\python.exe -m ruff check apps/crm config
```

---

## Prompt 3: Contacts, Companies and Leads

### Status: `[x] Completed` — Verified `crm/0002`, `contacts/0002`, `crm/0003` migrations, 11 tests passed (`apps/contacts` + `apps/crm`), and `ruff check` clean.

### Development Objectives
Implement full-featured `Company`, enhanced `Contact` (preserving 100% compatibility with existing `/api/contacts/`), and `Lead` models, filters, search, duplicate guards, ownership validation, and atomic Lead Conversion workflow.

### Database Models & Relationships
1. **`crm.Company` (Tenant DB):**
   - `name` (CharField 180, indexed), `domain` (CharField 255, blank, indexed), `website` (URLField blank), `industry` (CharField 100, blank), `company_size` (choices: `1-10`, `11-50`, `51-200`, `201-500`, `500+`, blank), `phone` (CharField 50, blank), `email` (EmailField blank), `address`, `city`, `state`, `country`, `annual_revenue` (DecimalField 14,2 nullable >= 0), `description` (TextField blank), `owner_id` (BigIntegerField indexed), `custom_fields` (JSONField default=dict), `is_archived` (BooleanField default=False), `created_at`, `updated_at`.
   - Case-insensitive duplicate prevention on `domain` (if non-empty) and exact `name` unless updating same record.
2. **Enhanced `contacts.Contact` (Tenant DB, backwards-compatible):**
   - Preserve existing fields (`first_name`, `last_name`, `email`, `company`, `phone`, `owner_id`, `created_at`, `updated_at`) and `ContactNote` intact so `ContactsAppTests` passes unchanged.
   - Add additive nullable/defaulted fields: `company_profile` (`ForeignKey("crm.Company", null=True, blank=True, on_delete=models.SET_NULL, related_name="contacts")`), `job_title` (CharField 120, blank), `lifecycle_stage` (choices: `subscriber`, `lead`, `opportunity`, `customer`, `evangelist`, `other`, default `"lead"`), `lead_source` (CharField 64, blank), `tags` (JSONField default=list), `custom_fields` (JSONField default=dict), `last_contacted_at` (DateTimeField null=True, blank=True), `is_archived` (BooleanField default=False).
3. **`crm.Lead` (Tenant DB):**
   - `first_name` (CharField 100), `last_name` (CharField 100, blank), `email` (EmailField blank, indexed), `phone` (CharField 50, blank), `company_name` (CharField 180, blank), `job_title` (CharField 120, blank), `status` (`new`, `contacted`, `qualified`, `unqualified`, `converted`, `lost`, default `"new"`), `source` (`website`, `referral`, `outbound`, `social`, `event`, `partner`, `other`, default `"website"`), `score` (PositiveSmallIntegerField default 0, validated 0..100), `estimated_value` (DecimalField 14,2 nullable >= 0), `owner_id` (BigIntegerField indexed), `assigned_to_id` (BigIntegerField null=True, blank=True, indexed), `next_follow_up_at` (DateTimeField null=True, blank=True), `notes_summary` (TextField blank), `custom_fields` (JSONField default=dict), `converted_at` (DateTimeField null=True, blank=True), `converted_contact` (`ForeignKey("contacts.Contact", null=True, blank=True, on_delete=models.SET_NULL, related_name="source_leads")`), `converted_company` (`ForeignKey("crm.Company", null=True, blank=True, on_delete=models.SET_NULL, related_name="source_leads")`), `converted_deal_id` (BigIntegerField null=True, blank=True — upgraded cleanly or FK to `crm.Deal` in Prompt 4; or define `PipelineStage`/`Deal` placeholder or add FK in Prompt 4 migration!), `created_at`, `updated_at`.

### API Endpoints & Business Logic
- `/api/crm/companies/`:
  - List/Create/Retrieve/Update/Delete with search (`name`, `domain`, `industry`, `email`), filters (`industry`, `company_size`, `owner_id`, `is_archived`), ordering (`name`, `annual_revenue`, `created_at`), pagination, `GET /api/crm/companies/{id}/contacts/` and `/summary/`.
- `/api/crm/contacts/`:
  - Full CRM Contact ViewSet exposing `company_profile`, `company_profile_detail`, `job_title`, `lifecycle_stage`, `tags`, `custom_fields`, `last_contacted_at`, `owner_detail`, communication/activity counts, search (`first_name`, `last_name`, `email`, `phone`, `company`, `job_title`), filters (`company_profile`, `lifecycle_stage`, `owner_id`, `is_archived`), duplicate email check governed by `CRMSetting.enable_duplicate_email_check`.
  - Keep `/api/contacts/` existing endpoint working identically for backward compatibility (auto-syncing `company` string when `company_profile` is linked).
- `/api/crm/leads/`:
  - Full Lead CRUD, filter by `status`, `source`, `assigned_to_id`, `score__gte`, search across name/email/company, score range validator (`0..100`).
  - `POST /api/crm/leads/{id}/convert/`:
    - Payload: `{create_company: bool, existing_company_id?: int, create_deal: bool, deal_title?: str, deal_amount?: decimal, stage_id?: int}`.
    - Inside atomic tenant + central outbox flow: blocks already-converted leads (`400`), resolves/creates `Company`, creates/links deduplicated `Contact`, creates `Deal` if `create_deal=true` (available once Prompt 4 lands; gracefully structured), sets `status="converted"`, `converted_at=now()`, records `AuditLog` (`crm.lead.converted`) and `OutboxEvent` (`crm.lead.converted`).

### Automated Testing & Acceptance Criteria
- Create `apps/crm/test_contacts_companies_leads.py` covering Company/Contact/Lead CRUD, duplicate prevention, cross-tenant `owner_id`/`assigned_to_id` spoofing rejection, RBAC roles, quota checks, search/filtering/pagination, and Lead Conversion idempotency (double convert returns `400`).
- Re-run `apps/contacts/tests.py` confirming 100% compatibility.

### Commands to Run for Verification
```powershell
.venv\Scripts\python.exe manage.py makemigrations
.venv\Scripts\python.exe -m pytest apps/contacts apps/crm/test_foundation.py apps/crm/test_contacts_companies_leads.py -v
.venv\Scripts\python.exe -m ruff check apps/contacts apps/crm
```

---

## Prompt 4: Sales, Deals and Pipeline Management

### Status: `[x] Completed` — Verified `crm/0004` migration, 11 CRM tests passed (`PipelineStage` seeding/RBAC/delete guard, Kanban, `move-stage`, Lead->Deal conversion), and `filters.py` lint fix applied.

### Development Objectives
Implement configurable multi-stage sales pipelines, Deal lifecycle management, weighted revenue forecasting, Kanban board aggregation endpoints, atomic drag-and-drop stage movement, and complete Lead-to-Deal conversion linkage.

### Database Models & Relationships
1. **`crm.PipelineStage` (Tenant DB):**
   - `name` (CharField 100), `slug` (SlugField 100, unique), `order` (PositiveIntegerField, indexed), `probability` (PositiveSmallIntegerField 0..100), `stage_type` (`open`, `won`, `lost`, default `"open"`), `color` (CharField 20 default `"#6366f1"`), `is_active` (BooleanField default=True), `created_at`, `updated_at`.
   - Service `ensure_default_pipeline_stages(tenant_db)` seeds idempotently if empty:
     - `Qualification` (10%, open), `Discovery` (25%, open), `Proposal` (50%, open), `Negotiation` (75%, open), `Closed Won` (100%, won), `Closed Lost` (0%, lost).
2. **`crm.Deal` (Tenant DB):**
   - `title` (CharField 200), `company` (FK `crm.Company`, null=True, blank=True, on_delete=SET_NULL, related_name="deals"), `primary_contact` (FK `contacts.Contact`, null=True, blank=True, on_delete=SET_NULL, related_name="deals"), `stage` (FK `crm.PipelineStage`, on_delete=PROTECT, related_name="deals"), `amount` (DecimalField 14,2, default 0.00, MinValueValidator(0)), `currency` (CharField 3, default `"USD"`), `probability` (PositiveSmallIntegerField 0..100), `expected_close_date` (DateField null=True, blank=True), `actual_close_date` (DateField null=True, blank=True), `lost_reason` (CharField 255, blank), `source` (CharField 64, blank), `owner_id` (BigIntegerField indexed), `assigned_to_id` (BigIntegerField null=True, blank=True, indexed), `position` (PositiveIntegerField default 0), `custom_fields` (JSONField default=dict), `is_archived` (BooleanField default=False), `created_at`, `updated_at`.
   - Update `Lead.converted_deal` FK on `crm.Lead` pointing to `crm.Deal` (`null=True, blank=True, on_delete=SET_NULL`).

### API Endpoints & Business Logic
- `/api/crm/stages/`:
  - Read for all org members; Create/Update/Delete restricted to `ADMIN`/`OWNER`. Auto-seeds default stages when tenant has none on list/board fetch. Prevents deleting a stage that still holds active deals unless migrated (`400 Conflict` message).
  - `POST /api/crm/stages/reorder/`: accepts `[{"id": stage_id, "order": idx}, ...]` (`ADMIN`/`OWNER` only).
- `/api/crm/deals/`:
  - Full CRUD with filters (`stage`, `stage_type`, `company`, `primary_contact`, `owner_id`, `assigned_to_id`, `expected_close_date__gte`/`lte`, `is_archived`), search (`title`, `company__name`), ordering (`amount`, `expected_close_date`, `created_at`, `position`).
  - Auto-populates `probability` from `stage.probability` if omitted on create. Sets `actual_close_date` when created directly in `won`/`lost` stage.
  - `GET /api/crm/deals/kanban/`: Returns ordered stages with deals list, per-stage `deal_count`, `total_value`, and `weighted_value` (`sum(amount * probability / 100)`), plus overall pipeline metrics.
  - `POST /api/crm/deals/{id}/move-stage/`: Payload `{stage_id, position?, lost_reason?}`. Atomically updates stage, position, probability (from target stage), sets `actual_close_date = today` if moving to `won`/`lost` or clears `actual_close_date = None` if reopened to `open`, writes `AuditLog` (`crm.deal.stage_changed`) and `OutboxEvent`.
- Wire `POST /api/crm/leads/{id}/convert/` to actually create the linked `Deal` (in target `stage_id` or first open stage) when `create_deal=true`.

### Automated Testing & Acceptance Criteria
- Create `apps/crm/test_deals_pipeline.py` testing default stage seeding, custom stage CRUD RBAC, delete protection on populated stages, deal creation & weighted pipeline math, Kanban response, `move-stage` state transitions (Won sets `actual_close_date`, Reopen clears it), and Lead Conversion creating Contact + Company + Deal atomically.

### Commands to Run for Verification
```powershell
.venv\Scripts\python.exe manage.py makemigrations
.venv\Scripts\python.exe -m pytest apps/crm/ -v
.venv\Scripts\python.exe -m ruff check apps/crm
```

---

## Prompt 5: Activities, Tasks, Reminders and Notes

### Status: `[x] Completed` — Verified `crm/0005` migration, 13 tests passed (entity link validation, `last_contacted_at` sync, overdue filter, timeline, Celery `process_due_crm_reminders`), and `ruff check` clean.

### Development Objectives
Implement multi-entity communication tracking (`Activity`), assignable follow-up tasks with due dates and reminder scheduling (`CRMTask`), rich notes (`CRMNote`), unified entity timeline aggregation, and Celery `TenantAwareTask` background reminder & assignment tasks.

### Database Models & Relationships
1. **`crm.Activity` (Tenant DB):**
   - `activity_type` (`call`, `meeting`, `email`, `follow_up`, `demo`), `subject` (CharField 200), `description` (TextField blank), `outcome` (CharField 200, blank), `status` (`scheduled`, `completed`, `canceled`, default `"completed"`), `scheduled_at` (DateTimeField null=True, blank=True), `completed_at` (DateTimeField null=True, blank=True), `duration_minutes` (PositiveIntegerField null=True, blank=True), `contact` (FK `contacts.Contact` null=True, blank=True, related_name="activities"), `company` (FK `crm.Company` null=True, blank=True, related_name="activities"), `lead` (FK `crm.Lead` null=True, blank=True, related_name="activities"), `deal` (FK `crm.Deal` null=True, blank=True, related_name="activities"), `owner_id` (BigIntegerField indexed), `assigned_to_id` (BigIntegerField null=True, blank=True, indexed), `created_at`, `updated_at`.
   - Business validation: at least one linked entity (`contact`, `company`, `lead`, or `deal`) must be supplied. On saving a completed activity linked to a `contact`, updates `contact.last_contacted_at`.
2. **`crm.CRMTask` (Tenant DB):**
   - `title` (CharField 200), `description` (TextField blank), `priority` (`low`, `medium`, `high`, `urgent`, default `"medium"`), `status` (`todo`, `in_progress`, `completed`, `canceled`, default `"todo"`), `due_at` (DateTimeField null=True, blank=True, indexed), `reminder_at` (DateTimeField null=True, blank=True, indexed), `reminder_sent_at` (DateTimeField null=True, blank=True), `completed_at` (DateTimeField null=True, blank=True), `owner_id` (BigIntegerField indexed), `assigned_to_id` (BigIntegerField null=True, blank=True, indexed), `contact`, `company`, `lead`, `deal` (nullable FKs), `created_at`, `updated_at`.
   - Validation: if `reminder_at` and `due_at` are both set, `reminder_at` should be reasonable; toggling status to `completed` sets `completed_at=timezone.now()`, reopening clears `completed_at`.
3. **`crm.CRMNote` (Tenant DB):**
   - `content` (TextField), `is_pinned` (BooleanField default=False), `author_id` (BigIntegerField indexed), `contact`, `company`, `lead`, `deal` (nullable FKs), `created_at`, `updated_at`.
   - Validation: at least one linked entity required; non-blank `content` required.

### API Endpoints & Celery Integration
- `/api/crm/activities/`: CRUD + `POST /api/crm/activities/{id}/complete/`, filters (`activity_type`, `status`, `contact`, `company`, `lead`, `deal`, `assigned_to_id`, `upcoming=true`).
- `/api/crm/tasks/`: CRUD + `POST /api/crm/tasks/{id}/complete/`, filters (`status`, `priority`, `assigned_to_id`, `overdue=true`, `due_today=true`, `contact`, `company`, `lead`, `deal`).
- `/api/crm/notes/`: CRUD with filters (`contact`, `company`, `lead`, `deal`, `is_pinned`), ordering `-is_pinned, -created_at`.
- `GET /api/crm/timeline/?entity_type=<contact|company|lead|deal>&entity_id=<id>`: Returns chronologically merged Activities, Notes, Tasks, and relevant `AuditLog` entries for that entity.
- **Celery Tasks (`apps/crm/tasks.py`):**
  - `process_due_crm_reminders` (`@shared_task(base=TenantAwareTask)` or central coordinator iterating `READY` tenants using `register_tenant_database` + `set_tenant_alias`): finds due `CRMTask` items (`reminder_at <= now`, `reminder_sent_at__isnull=True`, status not in `completed/canceled`), records `OutboxEvent` (`crm.task.reminder`), stamps `reminder_sent_at`, returns processed count. Register periodic schedule in `config/settings.py` `CELERY_BEAT_SCHEDULE`.
  - `send_crm_assignment_notification` (`TenantAwareTask`).

### Automated Testing & Acceptance Criteria
- Create `apps/crm/test_activities_notes_tasks.py` testing Activity/Task/Note creation, entity-link validation, `contact.last_contacted_at` auto-update, task completion/reopen timestamps, overdue filter, unified timeline endpoint, and Celery `process_due_crm_reminders` tenant context execution.

### Commands to Run for Verification
```powershell
.venv\Scripts\python.exe manage.py makemigrations
.venv\Scripts\python.exe -m pytest apps/crm/ -v
.venv\Scripts\python.exe -m ruff check apps/crm config
```

---

## Prompt 6: Custom Fields, Import/Export, Reports and Analytics

### Status: `[x] Completed` — Verified `crm/0006` migration, strict custom field validation, formula-safe CSV export/import (`dry_run`), `/api/crm/dashboard/`, `/api/crm/reports/`, `/api/crm/search/`, and `ruff check` clean.

### Development Objectives
Implement dynamic tenant-configurable Custom Fields with strict server-side validation, sanitized CSV Import/Export for CRM entities, global search, CRM Dashboard KPI aggregation, and Sales/Pipeline/Conversion Reports & Analytics APIs.

### Database Models & Validation Services
1. **`crm.CustomFieldDefinition` (Tenant DB):**
   - `entity_type` (`contact`, `company`, `lead`, `deal`), `key` (SlugField 64), `label` (CharField 120), `field_type` (`text`, `number`, `date`, `boolean`, `select`), `options` (JSONField default=list — non-empty list of strings when `field_type == 'select'`), `is_required` (BooleanField default=False), `is_active` (BooleanField default=True), `display_order` (PositiveIntegerField default=0), `created_at`, `updated_at`.
   - `UniqueConstraint(fields=["entity_type", "key"], name="crm_unique_custom_field_key")`.
2. **Server-Side Custom Field Validator (`apps/crm/services.py`):**
   - `validate_entity_custom_fields(entity_type, data, tenant_db, partial=False)`:
     - Validates unknown keys cleanly or allows schema-defined keys, checks required active fields on create (or when cleared on update), coerces/validates types (`number` -> int/float, `date` -> `YYYY-MM-DD`, `boolean` -> bool, `select` -> must be in `options`, `text` -> str). Raises structured DRF `ValidationError({"custom_fields": {...}})`.
   - Enforced inside `CompanySerializer`, `CRMContactSerializer`, `LeadSerializer`, and `DealSerializer`.

### API Endpoints & Analytics
1. `/api/crm/custom-fields/`: Full CRUD (`ADMIN`/`OWNER` mutate; all org members read), filterable by `entity_type`, `is_active`.
2. **CSV Import & Export (`apps/crm/csv_utils.py` & `views.py`):**
   - Security: Prevent CSV/Spreadsheet formula injection by prefixing values starting with `=`, `+`, `-`, `@`, `\t`, `\r` with `'` on export.
   - `GET /api/crm/export/{contacts|companies|leads|deals}/`: Streams CSV attachment supporting current query filters (`200 OK`, `text/csv`).
   - `POST /api/crm/import/{contacts|leads}/`: Accepts multipart `.csv` upload (or JSON `csv_content` fallback), checks row cap (e.g., max 2000 rows per import), checks `quota_registry`, validates each row, skips/reports duplicates cleanly (`dry_run=true` supported!), creates valid rows atomically or row-by-row with detailed summary `{created, skipped, errors: [{row, error}]}` + `AuditLog` (`crm.import.completed`).
3. **CRM Dashboard Endpoint (`GET /api/crm/dashboard/`):**
   - Real DB aggregations (never mock data!):
     - `counts`: `contacts`, `companies`, `leads`, `open_deals`, `won_deals`, `lost_deals`, `overdue_tasks`, `upcoming_activities`.
     - `revenue`: `won_revenue`, `open_pipeline_value`, `weighted_forecast`, `average_deal_size`, `currency`.
     - `conversion`: `total_leads`, `converted_leads`, `lead_conversion_rate`, `deal_win_rate`.
     - `pipeline_stages`: list of stages with `{id, name, slug, color, stage_type, count, total_value, weighted_value}`.
     - `upcoming_activities`: next 10 scheduled activities / due tasks.
     - `recent_updates`: latest 10 central `AuditLog` items for the tenant.
     - `usage`: quota usage metrics for `contacts`, `companies`, `leads`, `deals`.
4. **Reports & Analytics Endpoint (`GET /api/crm/reports/`):**
   - Query params: `date_from`, `date_to`, `owner_id`.
   - Returns: `revenue_by_month` (monthly won revenue & count), `leads_by_source` (count + converted count + conversion %), `leads_by_status`, `deals_by_stage`, `team_performance` (won deals value, open deals value, completed activities per owner resolved cleanly via central `User`).
5. **Global CRM Search (`GET /api/crm/search/?q=...`):**
   - Queries across Contacts, Companies, Leads, Deals, Tasks (capped at 5–8 per category) with fast response.

### Automated Testing & Acceptance Criteria
- Create `apps/crm/test_custom_fields_csv_reports.py` covering custom field type validation (`select`, `number`, `date`, `boolean`, `is_required`), CSV export formula-injection sanitization, CSV import dry-run & creation & error reporting, `/api/crm/dashboard/` metrics accuracy, `/api/crm/reports/` analytics, and `/api/crm/search/`.

### Commands to Run for Verification
```powershell
.venv\Scripts\python.exe manage.py makemigrations
.venv\Scripts\python.exe -m pytest apps/crm/ -v
.venv\Scripts\python.exe -m ruff check apps/crm
```

---

## Prompt 7: Complete CRM Frontend

### Status: `[x] Completed` — Built commercial responsive CRM shell ([crm.html](file:///c:/Users/A/Desktop/Boilerplate/templates/crm.html), [crm_api.js](file:///c:/Users/A/Desktop/Boilerplate/static/js/crm_api.js), [crm_core.js](file:///c:/Users/A/Desktop/Boilerplate/static/js/crm_core.js)); verified `test_crm_portal_shell_renders` and `test_foundation.py` (`4 passed in 10.38s`).

### Development Objectives
Build a commercial-grade, responsive SaaS CRM web application at `/crm/` (`templates/crm.html` + structured static JS/CSS or modular template partials) delivering Dashboard, Contacts, Companies, Leads, Deals Kanban Pipeline, Activities, Tasks, and Notes using SaaSForge's Tailwind + FontAwesome stack, while keeping `/` (`templates/dashboard.html`) intact with clear navigation to `/crm/`.

### Frontend Implementation & UI/UX Requirements
1. **Navigation & Layout Architecture (`templates/crm.html`):**
   - Responsive collapsible **Left Sidebar** (desktop fixed, mobile slide-over drawer) + clean **Top Header** with:
     - SaaSForge CRM brand + link back to TaskFlow Portal (`/`).
     - Global instant search (`Ctrl+K` / search input calling `/api/crm/search/` with dropdown jump-to-entity results).
     - Organization switcher (`X-Organization`), `+ Create Org`, Role badge (`OWNER`/`ADMIN`/`MEMBER`/`VIEWER`), `+ Quick Create` dropdown (`New Contact`, `New Company`, `New Lead`, `New Deal`, `Log Activity`, `New Task`), User menu + Logout.
   - Sidebar Sections:
     - **Core CRM:** Dashboard, Contacts, Companies, Leads, Deals Pipeline, Activities & Tasks
     - **Intelligence:** Reports & Analytics
     - **Workspace:** Team & RBAC, Plans & Billing, Audit & Settings
   - Full JWT Authentication flow (Sign In / Sign Up modal sharing `localStorage` token & `activeOrg` keys seamlessly with `/`!).
2. **Core CRM Views:**
   - **Dashboard:** KPI summary cards (Contacts, Companies, Open Pipeline, Won Revenue, Conversion Rate), interactive SVG/HTML Pipeline Funnel & Stage Breakdown bars, Upcoming Activities & Overdue Tasks widget, Recent Activity Feed, Quota summary.
   - **Contacts:** Searchable, filterable, paginated table (`lifecycle_stage`, `company_profile`), sortable columns, Create/Edit Contact modal, **Slide-Over Detail Drawer** displaying Contact profile, Company badge, Custom Fields, pinned & chronological Notes composer, Activity timeline, Linked Tasks & Deals.
   - **Companies:** Searchable table/card grid with industry/size/revenue, Create/Edit modal, Slide-Over Detail Drawer showing Company profile, Custom Fields, associated Contacts list, associated Deals, and Notes/Activities.
   - **Leads:** Lead pipeline table with Source badges, visual Lead Score meter (`0..100`), Status pills, Follow-up dates, Create/Edit Lead modal, **Convert Lead Modal** (configure Company, Contact, and optional Deal creation in 1 click).
   - **Deals & Sales Pipeline:**
     - **Kanban Board** with HTML5 Drag-and-Drop across `PipelineStage` columns (updating `POST /api/crm/deals/{id}/move-stage/` optimistically with rollback on error) plus stage selector fallback for accessibility/mobile, column deal counts + total & weighted dollar values, plus Toggle to Table/List view, and Deal Detail Drawer (stage progression bar, expected close date, notes, activities, tasks).
   - **Activities & Tasks:** Filterable Activity feed + Task list with priority badges, due/overdue indicators, reminder timestamp, one-click Complete toggle, Log Call/Meeting/Email/Follow-up modal, Create Task modal.
3. **UI Craft & States:**
   - Explicit loading skeletons/spinners, illustrated empty states with CTA buttons, clear inline validation errors from DRF JSON responses, confirmation modals/prompts before destructive deletes, toast notifications, RBAC-aware button states (`VIEWER` sees read-only notice & hidden mutation buttons).

### Automated Testing & Acceptance Criteria
- Add Django template rendering test verifying `GET /crm/` returns `200 OK` with expected CRM shell markup and `GET /` still renders TaskFlow cleanly.
- Verify no syntax errors in JS and responsive layout via Playwright check.

### Commands to Run for Verification
```powershell
.venv\Scripts\python.exe -m pytest apps/crm/ apps/projects/test_tasks_and_dashboard.py -v
```

---

## Prompt 8: Frontend-Backend Integration and Advanced UI

### Status: `[x] Completed` — Implemented [crm_advanced.js](file:///c:/Users/A/Desktop/Boilerplate/static/js/crm_advanced.js) (CSV dry-run/import wizard, Reports & Analytics, Team RBAC, Plans & Billing, CRM Settings, Custom Fields Builder, Pipeline Stages Config, Audit Trail) and linked CRM from [dashboard.html](file:///c:/Users/A/Desktop/Boilerplate/templates/dashboard.html); verified `10 passed`.

### Development Objectives
Complete all advanced CRM UI modules and deepen live API integrations so every backend endpoint built in Prompts 2–6 has a polished, working interface in `/crm/` with zero dummy/hardcoded data.

### Frontend & Integration Requirements
1. **Dynamic Custom Fields Engine in UI:**
   - In **Workspace -> Settings -> Custom Fields Builder** (`ADMIN`/`OWNER`): create, edit, deactivate custom fields for `contact`, `company`, `lead`, `deal` (`text`, `number`, `date`, `boolean`, `select` with options).
   - Dynamically render active custom field inputs inside Contact, Company, Lead, and Deal create/edit modals AND display custom field values cleanly inside every Entity Detail Drawer.
2. **CSV Import & Export Wizard:**
   - One-click **Export CSV** buttons on Contacts, Companies, Leads, and Deals views (authenticated fetch -> Blob download preserving headers).
   - **Import CSV Modal** for Contacts & Leads: upload `.csv`, run **Validate / Dry-Run Preview**, display `{created, skipped, errors}` summary table with row numbers, then confirm actual import & refresh table.
3. **Reports & Analytics Screen:**
   - Date-range & Owner filters querying `GET /api/crm/reports/`.
   - Render SVG/Canvas/CSS visual charts for:
     - Monthly Won Revenue Trend
     - Lead Source Performance & Conversion Funnel table
     - Deal Stage Distribution
     - Team Performance Leaderboard
4. **Pipeline Stage Configuration & CRM Settings UI:**
   - Inside **Workspace -> CRM Settings** (`ADMIN`/`OWNER` editable, `MEMBER`/`VIEWER` read-only): edit currency, fiscal month, duplicate email guard, stale deal threshold, auto-company-on-convert, and create/edit/reorder `PipelineStage` items!
5. **Integrated Team RBAC, Plans & Billing, and Audit Logs:**
   - Wire `/api/members/`, `/api/invitations/`, `/api/plans/`, `/api/subscription/`, `/api/subscription/change-plan/`, and `/api/audit-logs/` directly into `/crm/`'s Workspace screens so a user never has to leave `/crm/` to manage their org, invite teammates (`MEMBER`/`VIEWER`/`ADMIN`), change subscription tier, or inspect audit trails.
6. **Bi-Directional Navigation with `/` (`templates/dashboard.html`):**
   - Add a sleek `"SaaSForge CRM"` button in `templates/dashboard.html` navbar pointing to `/crm/` without breaking any TaskFlow test assertions.

### Automated Testing & Acceptance Criteria
- Verify every interactive workflow end-to-end against live backend endpoints (zero console errors, zero `404`/`500` network calls on valid user journeys).
- Verify TaskFlow `templates/dashboard.html` still passes `test_frontend_dashboard_view_renders`.

### Commands to Run for Verification
```powershell
.venv\Scripts\python.exe -m pytest apps/crm/ apps/projects/ apps/contacts/ -v
```

---

## Prompt 9: Complete Testing, Security and Validation

### Status: `[x] Completed` — Verified `apps/crm/test_tenant_isolation_and_security.py` (`3 passed`), full suite (`156 passed, 2 skipped` across `common`, `contacts`, `crm`, `tenants`, `subscriptions` + `17 passed` in `apps/projects/tests.py`), and live Playwright Chromium E2E (`E2E_PASSED`, 0 console/page/5xx errors, 390px responsive verified).

### Development Objectives
Harden the CRM against multi-tenant leaks, RBAC bypasses, cross-tenant ID injection, CSV injection, race conditions, and frontend regressions, and execute both automated pytest suites and real-browser Playwright E2E verification.

### Comprehensive Test & Security Verification Requirements
1. **Dedicated Security & Isolation Suite (`apps/crm/test_tenant_isolation_and_security.py`):**
   - Cross-tenant isolation across two provisioned tenant DB aliases (`tenant_a` and `tenant_b`): creating Companies, Contacts, Leads, Deals, Stages, Activities, Tasks, Notes, Custom Fields in Tenant A is strictly invisible in Tenant B; accessing Tenant A's object IDs with `X-Organization: tenant_b` returns `404`.
   - ID injection spoofing tests: supplying `owner_id` / `assigned_to_id` of a non-member (user in Tenant B only) returns `400 ValidationError`.
   - Supplying `company_profile` / `stage` / `contact` / `deal` IDs belonging only to Tenant A inside Tenant B requests fails with `400`/`404` and never leaks data.
   - Complete RBAC permission matrix tests across `OWNER`, `ADMIN`, `MEMBER`, `VIEWER`, and external authenticated user on every CRM endpoint (`/settings/`, `/stages/`, `/custom-fields/`, `/companies/`, `/contacts/`, `/leads/`, `/deals/`, `/activities/`, `/tasks/`, `/notes/`, `/import/`, `/export/`, `/reports/`, `/dashboard/`, `/search/`).
   - Quota limit enforcement tests for `contacts`, `companies`, `leads`, `deals` including plan upgrade behavior.
   - OpenAPI schema smoke test (`GET /api/schema/` and `GET /api/docs/` succeed cleanly with all CRM routes).
   - Query performance check (`assertNumQueries` ceiling on Contact/Deal list serializers verifying batched user resolution).
2. **Full Existing + New Test Suite Execution:**
   - Run ALL apps: `apps/common`, `apps/contacts`, `apps/crm`, `apps/projects`, `apps/subscriptions`, `apps/tenants`.
   - Also execute PostgreSQL tenant isolation test verification against live PostgreSQL if available.
3. **Real-Browser End-to-End Verification (Playwright Chrome):**
   - Start live Django server, run Playwright test script checking:
     - Register user -> Create organization -> Redirect/open `/crm/`
     - Create Company -> Create Contact linked to Company -> Add Note & Activity -> Verify Slide-over Drawer
     - Create Lead -> Convert Lead -> Verify Contact + Company + Deal created
     - Open Deals Kanban -> Drag/Move Deal across stages -> Verify column totals update
     - Create CRM Task & Custom Field -> Export CSV -> Check Reports page -> Check Team/Billing/Audit tabs
     - Verify mobile/tablet responsive viewport (`390x844` and `1440x900`) without horizontal overflow or JS console errors / failed HTTP 5xx requests.

### Acceptance Criteria
- 100% pass rate on all CRM and core SaaSForge tests (`pytest`).
- Zero console errors, zero uncaught page errors, zero 5xx responses during Playwright full E2E run.
- `ruff check .` passes cleanly with zero errors on modified/added code.

### Commands to Run for Verification
```powershell
.venv\Scripts\python.exe -m ruff check apps config
.venv\Scripts\python.exe -m pytest -v
```

---

## Prompt 10: Production Readiness and Final Audit

### Status: `[x] Completed` — Verified `manage.py check`, `makemigrations --check --dry-run`, `collectstatic --noinput` (`167 static files copied, 475 post-processed`), `MULTI_DB_SEPARATION_OK 20 14`, `verify_foundation_only.py` (`ALL FOUNDATION-ONLY ARCHITECTURAL CHECKS PASSED`), updated `README.md`, and published `CRM_FINAL_REPORT.md`.

### Development Objectives
Verify deployment readiness across static assets, database migrations (fresh central vs tenant DB separation), system checks, OpenAPI documentation, project documentation (`README.md`), and publish the comprehensive `CRM_FINAL_REPORT.md`.

### Exact Audit & Readiness Requirements
1. **Django & Static Readiness:**
   - Run `manage.py check` (and `--deploy` dry inspection noting dev vs prod env vars).
   - Run `manage.py collectstatic --noinput` verifying WhiteNoise `CompressedManifestStaticFilesStorage` compiles cleanly with zero missing static references.
   - Verify `manage.py makemigrations --check --dry-run` reports `No changes detected`.
2. **Multi-DB Migration Isolation Verification:**
   - Verify freshly migrated `default` DB contains central tables (`tenants_tenant`, `subscriptions_plan`, etc.) and does NOT contain tenant CRM tables (`crm_company`, `crm_deal`, `contacts_contact`) when `DJANGO_ALLOW_DEFAULT_TENANT=false`.
   - Verify freshly migrated tenant DB contains all CRM tables (`crm_company`, `crm_lead`, `crm_deal`, `crm_pipelinestage`, `crm_activity`, `crm_crmtask`, `crm_crmnote`, `crm_customfielddefinition`, `crm_crmsetting`, `contacts_contact`) and zero central tables.
   - Verify `DJANGO_ENABLE_DEMO_APPS=false` foundation-only mode still passes `python scripts/verify_foundation_only.py`.
3. **Documentation & Final Report:**
   - Update `README.md` with clear SaaSForge CRM quick access (`/crm/`), feature summary, and API overview while preserving One-Command Setup docs.
   - Create `CRM_FINAL_REPORT.md` containing:
     - Implemented modules & architectural decisions
     - Complete database models summary (Central vs Tenant DB)
     - Complete API endpoint catalog
     - Frontend screens & capabilities
     - Exact executed test results & verification outputs
     - Security & isolation audit results
     - Known limitations & deployment instructions.

### Acceptance Criteria
- Clean working repository, all automated suites passing after final edits, static collection + migration checks passing, `README.md` updated, and `CRM_FINAL_REPORT.md` finalized with strictly verified facts and command outputs.

### Commands to Run for Verification
```powershell
.venv\Scripts\python.exe manage.py check
.venv\Scripts\python.exe manage.py makemigrations --check --dry-run
.venv\Scripts\python.exe manage.py collectstatic --noinput
.venv\Scripts\python.exe -m ruff check apps config
.venv\Scripts\python.exe -m pytest -q
```
