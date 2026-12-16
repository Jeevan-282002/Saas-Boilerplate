# SaaSForge CRM Intelligence Engine — Production Readiness Assessment & Migration Guide

**Assessment Date:** 2026-12-16  
**Workspace:** `c:\Users\A\Desktop\Boilerplate`  
**Stack Verified:** Django `5.2.18`, DRF, `google-genai` SDK (`gemini-3.5-flash-lite`, `gemini-3.5-flash`, `gemini-embedding-001`), PostgreSQL `17-alpine`, Redis `7-alpine`, Celery `5.7.0` Worker + Beat (`UTC`), WhiteNoise + Gunicorn (`compose.yaml`).

> [!IMPORTANT]
> **Readiness Summary (Verified Live + Operational Caveats):**
> - **All Critical Live Integrations Are Now `VERIFIED` & Passing:** Real Google Gemini API calls (`gemini-3.5-flash-lite` structured JSON generation + `gemini-embedding-001` 768-dim embeddings), live `503` retry recovery, live token/cost telemetry, cross-tenant semantic search isolation, live Docker PostgreSQL 17 + Redis 7 + Celery Worker + Celery Beat execution, headless Chromium E2E, and the **full 197-test backend suite (`197 passed, 0 skipped`)** all succeeded.
> - **External Deployment Caveats (Required Before Multi-Tenant High-Scale / Production Rollout):**
>   1. **API Tier/Quota:** Live tests showed the current developer key's free-tier quota returns `429 RESOURCE_EXHAUSTED` on Pro-tier models (`gemini-pro-latest`) and Google deprecated `gemini-2.5-flash` (`404 NOT_FOUND`). Production traffic requires a billed Gemini API / Vertex tier sized for tenant RPM/TPM limits.
>   2. **`pgvector` Extension Not Packaged in Current Postgres Image:** `boilerplate-db-1` runs vanilla `postgres:17-alpine` (`pgvector_installed: false`), so vector search runs safely in bounded Python cosine mode (`<= 500` rows/query, ~50–560 ms depending on live query embedding call). High-volume tenants (>1,000 memories/tenant) should apply the reversible `pgvector/pgvector:pg17` upgrade plan below.
>   3. **Production Secret/TLS Environment Variables:** Deployment environments (`DJANGO_ENV=production`) must inject high-entropy `DJANGO_SECRET_KEY`, `GEMINI_API_KEY`, PostgreSQL credentials, and HTTPS/HSTS variables (`DJANGO_SECURE_SSL_REDIRECT`, `DJANGO_SECURE_HSTS_SECONDS`, `DJANGO_TRUST_X_FORWARDED_PROTO`) via a secret manager rather than local `.env`.

---

## 1. Existing Gemini Integration & Environment Configuration

- **Configuration Variables (`config/settings.py`, `.env.example`, `.env`):**
  - `GEMINI_API_KEY`: Configured via environment (now stored in gitignored `.env`; never committed to `.env.example` or repo). Verified never echoed in console logs, Docker logs (`SENSITIVE_LOG_HITS=0`), `AIExecutionLog.error_message`, or HTTP `503` payloads (`apps/crm_ai/security.py::scrub_sensitive_error` masks `AIza...`, `AQ....`, `?key=...`, and header secrets).
  - `AI_PROVIDER_MODE`: Supports `auto` (default — live Gemini when `GEMINI_API_KEY` is set, deterministic fallback on upstream error), `live` (strict fail-closed HTTP `503`), and `mock` (offline deterministic engine).
  - `GEMINI_MODEL_FAST`: Updated from deprecated `gemini-2.5-flash` (`404 NOT_FOUND` on Google API) to **`gemini-3.5-flash-lite`** (verified live `HTTP 200 OK`, `1,547 ms`).
  - `GEMINI_MODEL_REASONING`: Updated to **`gemini-3.5-flash`** (verified live `HTTP 200 OK`, thinking tokens accounted via `thoughts_token_count`; `gemini-pro-latest` hit `429 RESOURCE_EXHAUSTED` on developer tier). Existing legacy `AISetting` rows still holding `"gemini-2.5-flash"` / `"gemini-2.5-pro"` are transparently mapped in `GeminiGateway.generate_structured()` unless overridden explicitly.
  - `GEMINI_EMBEDDING_MODEL`: **`gemini-embedding-001`** (verified live `HTTP 200 OK`, `459–602 ms`).
  - `GEMINI_EMBEDDING_DIM`: **`768`** (bounds `64..3072`; `EmbedContentConfig(output_dimensionality=768)`).
  - `GEMINI_TIMEOUT_SECONDS`: **`20`** (passed to `genai.Client(http_options=types.HttpOptions(timeout=20000))`).
  - `GEMINI_MAX_RETRIES`: **`2`** (exponential backoff `0.25s`, `0.50s`; verified live recovering from Google `503 UNAVAILABLE` during `verify_live_gemini_full.py`).

---

## 2. Safe Live Gemini Verification Procedure

Use the fail-closed verification pipeline whenever rotating keys, changing models, or deploying to staging/production:

1. **CLI Pre-Flight Check (Non-Destructive / Tenant-Scoped):**
   ```powershell
   python manage.py verify_gemini_live --tenant-slug <tenant-slug>
   ```
   - Fails immediately (`CommandError`, exit code `1`) if `GEMINI_API_KEY` is missing or if `provider_mode != "live"`.
   - Executes a real `generate_content` schema probe and `embed_content` (`768`-dim) call cleanly inside `AI_PROVIDER_MODE="live"`.
2. **Isolated Automated Integration Test:**
   ```powershell
   $env:RUN_LIVE_GEMINI_TESTS='1'
   pytest apps/crm_ai/test_infrastructure.py -k LiveGeminiConnectivityTests -v
   ```
   - Runs strictly inside an isolated disposable Django test database without altering production or local demo records.
3. **Post-Check Log Hygiene Audit:**
   ```powershell
   docker compose logs --no-color --tail 250 api worker beat | Select-String -Pattern "AQ\.|AIza[0-9A-Za-z_-]{10,}|GEMINI_API_KEY=.+"
   ```
   - Must return `0` matches.

---

## 3. Distinction Between `mock`, `fallback`, and `live` Modes

| Attribute | `mock` Mode | `fallback` Mode (`auto` on error) | `live` Mode |
|-----------|-------------|----------------------------------|-------------|
| **Trigger Condition** | `AI_PROVIDER_MODE=mock`, or `auto` with empty `GEMINI_API_KEY` | `AI_PROVIDER_MODE=auto` when live Gemini API errors/circuit opens | `GEMINI_API_KEY` set + `AI_PROVIDER_MODE=live` (or `auto` succeeding) |
| **`AIExecutionLog.provider_mode`** | `"mock"` | `"fallback"` | `"live"` |
| **`AIExecutionLog.status`** | `FALLBACK` (`"fallback"`) | `FALLBACK` (`"fallback"`) | `SUCCESS` (`"success"`) or `ERROR` (`"error"`) |
| **Failure Behavior** | Serves deterministic output | Logs error (`scrub_sensitive_error`), returns deterministic schema | **Never falls back**; raises `AIServiceError` (HTTP `503`) |
| **Embedding Vectors** | Deterministic 64-dim hash | Deterministic 64-dim hash | Live `768`-dim `gemini-embedding-001` (`ERROR` if empty list returned) |
| **Frontend Display** | Amber `Offline / Mock Mode` badge | Reflected in execution logs | Green `Live Gemini` badge in `/crm/` Command Center |

---

## 4. Inspection of Current `JSONField` Embedding Implementation

- **Model Storage (`apps/crm_ai/models.py::CustomerMemoryEntry`):**
  - `embedding = models.JSONField(default=list, blank=True)`
  - `embedding_dim = models.PositiveSmallIntegerField(default=0)`
  - `embedding_model = models.CharField(max_length=80, blank=True)`
  - `content_hash = models.CharField(max_length=64, db_index=True)` (enables idempotent skip when content unchanged and embedding already present).
- **Similarity & Retrieval (`apps/crm_ai/memory.py::semantic_search_memory`):**
  - Queries use `task_type="RETRIEVAL_QUERY"` (`RETRIEVAL_DOCUMENT` on ingestion).
  - Fetches up to `500` tenant-scoped rows via `CustomerMemoryEntry.objects.using(tenant_db)`, guards against mixed dimensions (`dim_mismatch = len(entry_vec) != target_dim` -> sets cosine to `0.0` rather than failing dot product), and blends normalized cosine similarity with bounded lexical boost (`min(0.35, hits * 0.12)`).
  - **Empirical Live Calibration:** Measured live `gemini-embedding-001` (`768`-dim) cosine distribution: relevant matches score `0.6812`–`0.7856`, whereas unrelated CRM notes and `"quantum gravity astrophysics"` cluster at `0.4826`–`0.5993`. `semantic_search_memory()` now applies **`0.65`** minimum score when `target_dim >= 256` (live dense vectors) and **`0.15`** when `target_dim < 256` (64-dim orthogonal hashes).
- **Schema Compatibility Fix Verified Across All 9 LLM Schemas:** Live execution caught `google-genai` rejecting `dict[str, Any]` (`additionalProperties is not supported in the Gemini API`) on `_CompiledWorkflowSchema`; replaced with typed `_ActionParamsSchema` and `value: str | int | float | list[str]`. Verified all 9 Pydantic schemas (`_LeadAnalysisSchema`, `_FollowupDraftSchema`, `_HealthNarrativeSchema`, `_MeetingAnalysisSchema`, `_DealAutopsySchema`, `_ContextualAnswerSchema`, `_ChatSummarySchema`, `_ProbeOutputSchema`, `_CompiledWorkflowSchema`) pass `google.genai._transformers.t_schema` cleanly.

---

## 5. `pgvector` Migration Plan Compatible with PostgreSQL 17 (With Rollback)

> **Current Reality Check:** Live `boilerplate-db-1` runs `postgres:17-alpine`. Querying `pg_available_extensions WHERE name LIKE '%vector%'` returned **0 rows**. No container image has been replaced without this plan.

### Phase 1: Backup & Zero-Downtime Prep (Keep `JSONField` Dual-Write)
1. Take full logical backups (`pg_dump -Fc`) of `default` and every active `tenant_*` database on `postgres:17-alpine`.
2. Add optional `pgvector>=0.3,<0.4` Python dependency cleanly so SQLite dev/tests keep working without Postgres extensions.

### Phase 2: Additive Schema Migration (No Destructive Drops)
1. Add nullable `embedding_vector = VectorField(dimensions=768, null=True, blank=True)` (only active on Postgres when `vector` extension is enabled, or managed cleanly via raw conditional PostgreSQL migration SQL `RunSQL`) **while preserving existing `embedding` (`JSONField`) untouched**.
2. Swap image in `compose.yaml` (staging first, then production maintenance window) from `postgres:17-alpine` to **`pgvector/pgvector:pg17`** (PostgreSQL 17 major version matches `postgres_data` binary format; execute `pg_upgrade`/dump-restore if upgrading across minor/alpine libc collation boundaries — `pgvector/pgvector:pg17` is Debian/Alpine selectable; choose `pgvector/pgvector:0.8.0-pg17` Debian or matching collation dump/restore!). *Safer rule: always dump & restore across Alpine (musl) -> Debian (glibc) Postgres images to prevent index collation corruption!*

### Phase 3: Enable Extension & Index Per Tenant DB
Run idempotently per tenant DB alias (`tenant_*` + `default`):
```sql
CREATE EXTENSION IF NOT EXISTS vector;
-- After backfilling embedding_vector from existing JSONField/Gemini:
CREATE INDEX CONCURRENTLY IF NOT EXISTS crm_ai_mem_hnsw_idx
  ON crm_ai_customermemoryentry
  USING hnsw (embedding_vector vector_cosine_ops)
  WITH (m = 16, ef_construction = 64);
```
- Validate with `check_pgvector_support(tenant_db)` (`pgvector_installed: true`), then switch `semantic_search_memory` read path behind a feature flag/auto-check to `CosineDistance("embedding_vector", query_vec)`.

### Phase 4: Safe Rollback Plan
1. Toggle vector read path back to `python_cosine` over `embedding` (`JSONField`), which stayed dual-written and untouched.
2. Optionally drop index (`DROP INDEX IF EXISTS crm_ai_mem_hnsw_idx;`) without losing any memory rows or JSON embeddings.
3. Restore pre-upgrade `pg_dump -Fc` snapshot into `postgres:17-alpine` if reverting the container image.

---

## 6. Safe Reindexing of Existing Mock Embeddings

Never delete existing `CustomerMemoryEntry` records during model/dimension upgrades. Use the built-in non-destructive backfill pipeline:
1. **Dry-Run Assessment:**
   ```powershell
   python manage.py reindex_crm_memory --dry-run
   # Or target one tenant: python manage.py reindex_crm_memory --tenant-slug <slug> --dry-run
   ```
   Reports `total_entries`, `candidates` (`embedding_dim != 768` or `embedding_model != target_model` or empty vector), without mutating data or spending API tokens.
2. **Batched Execution (Preserves Old Vector on API Error):**
   ```powershell
   python manage.py reindex_crm_memory --batch-size 50
   ```
   Or enqueue asynchronously per tenant via `reindex_tenant_memory_task.apply_async(kwargs={"batch_size": 50, "_tenant_alias": alias})`.
   - Verified live against Google `gemini-embedding-001` (`task-999`): `1` legacy `64`-dim mock entry + `2` live `768`-dim entries -> dry-run detected `candidates=1`; live execution reindexed `1`, failed `0`, upgrading `embedding_dim` from `64` to `768` cleanly while leaving existing `768`-dim rows untouched.

---

## 7. Multi-Tenant Semantic Search Isolation (Verified Live)

Verified both with mocked/offline dual SQLite DBs (`MultiTenantAIDatabaseIsolationTests` + `audit_suite.py`) AND with **live 768-dim `gemini-embedding-001` embeddings (`verify_live_gemini_full.py`, `task-999`)** and **live Docker Postgres + Redis Celery workers (`verify_docker_redis_celery.py`, `task-1045`)**:
- Tenant 1 (`live_t1`) held Apex SOC2/Pricing/SAML notes; Tenant 2 (`live_t2`) held confidential BioHealth HIPAA BAA notes.
- Querying Tenant 1 for `"information security certification audit attestation"` returned `Security Compliance & SOC2 Audit` #1 (`score=1.0327`, `dim=768`, `560.02 ms`).
- Querying Tenant 1 for Tenant 2's confidential terms (`"HIPAA BAA clinical"`) returned **`0` results**; querying Tenant 2 for Tenant 1's terms (`"Apex Okta SAML SOC2"`) returned **`0` results**.
- Cross-tenant API calls returned `403 Forbidden` on `11/11` endpoints.

---

## 8. Celery Worker & Celery Beat Configuration Review

- **Broker & Result Backend (`config/settings.py`):** `CELERY_BROKER_URL = REDIS_URL`, `CELERY_RESULT_BACKEND = REDIS_URL` (`redis://redis:6379/0`), `CELERY_TIMEZONE = "UTC"`, `CELERY_ENABLE_UTC = True`, `CELERY_TASK_TRACK_STARTED = True`, `CELERY_TASK_TIME_LIMIT = 1800`.
- **Registered Beat Schedule (`CELERY_BEAT_SCHEDULE`):**
  - `expire-subscriptions-hourly` (`3600s`)
  - `process-crm-task-reminders` (`300s`)
  - `recompute-crm-ai-health-scores` (`21600s`)
  - `scan-stale-leads-workflows` (`3600s`)
- **Retry, Deduplication & Context Isolation:**
  - Fixed `TenantAwareTask.__call__` & added `TenantAwareTask.retry()` (`apps/common/tasks.py`) so `_tenant_alias` and `_correlation_id` propagate cleanly across Celery retries.
  - Configured `24h` stale-lead deduplication (`dedupe_window_minutes=1440`) on `lead.stale`/`deal.stale` so hourly Beat scans never duplicate follow-up tasks.
  - Live Docker verification (`task-1045`) confirmed `worker-1` executed `index_entity_memory_task` using live Google `gemini-embedding-001` (`HTTP 200 OK` in `2.76s`), `scan_stale_leads_for_workflows` x2 (run #2 skipped cleanly via 24h dedupe), and `recompute_tenant_health_scores` (`0.13s`), with strict DB isolation between dynamic Postgres tenant DBs.

---

## 9. Resolved PostgreSQL Provisioning Test Configuration

Previously, `PostgreSQLOrganizationProvisioningTests` (`apps/tenants/test_provisioning.py:472,:531`) skipped under SQLite (`2 skipped`) and errored when run against `127.0.0.1:5432` without `DJANGO_TENANT_DATABASES` (`ImproperlyConfigured: ... refers to 'tenant_a'`). Additionally, `.env` had `DJANGO_TENANT_DATABASES` pointing to `@localhost:5432` while `DATABASE_URL` pointed to `@db:5432`.

- **Resolution Applied:**
  1. Updated `.env`'s `DJANGO_TENANT_DATABASES` hosts from `@localhost:5432` to `@db:5432` for Docker parity.
  2. Documented & executed full host PostgreSQL test command passing explicit `DATABASE_URL`, `TENANT_DATABASE_ADMIN_URL`, and `DJANGO_TENANT_DATABASES` mapped to `127.0.0.1:5432` plus `RUN_LIVE_GEMINI_TESTS=1`.
  3. **Outcome (`task-1019`):** All **`197` collected tests passed (`197 passed, 0 skipped` in `412.66s`)**, including both PostgreSQL multi-DB provisioning tests (`test_partial_database_creation_can_be_recovered_without_dropping_database`, `test_signup_creates_and_routes_to_a_migrated_tenant_database`) and live Google Gemini connectivity (`LiveGeminiConnectivityTests`).

---

## 10. Final Readiness Matrix (Strict Evidence Separation)

| Capability Area | Verification Method | Status | Notes / Scope |
|-----------------|---------------------|--------|---------------|
| **Live Gemini Generation & Structured JSON** | Live HTTPS calls + mocked error/timeout tests (`task-964`, `task-999`, `task-1019`) | **READY (Verified Live)** | `gemini-3.5-flash-lite` & `gemini-3.5-flash` verified live; legacy `2.5` auto-upgraded; free-tier key hits `429` on Pro models (`gemini-pro-latest`). |
| **Live Gemini Embeddings & Reindexing** | Live `gemini-embedding-001` (`768`-dim) + reindex migration (`task-999`, `task-1045`) | **READY (Up to ~500 rows/tenant)** | Empirically calibrated threshold (`0.65` for dense `768`-dim); requires `pgvector` upgrade (Section 5) before high-scale vector search. |
| **Multi-Tenant Isolation & Security** | Dual Postgres/SQLite DBs, RBAC, PII & secret scrubbing (`SENSITIVE_LOG_HITS=0`) | **READY (Verified Live)** | Zero cross-tenant leakage across HTTP, DB, semantic search, and Celery workers. |
| **Celery Worker, Beat & Redis Execution** | Rebuilt Docker `api`/`worker`/`beat` + Redis `PING` + `.apply_async` (`task-1045`) | **READY (Verified Live)** | Retry tenant propagation fixed; 24h Beat stale dedupe verified live. |
| **Full Automated Test Suite + Browser E2E** | `pytest` (`197/197`), `e2e_ai_crm.py`, `audit_suite.py`, foundation & router scripts | **READY (Verified Live)** | `0` failed, `0` skipped; `0` console/page/5xx browser errors. |
| **Production Infrastructure Cutover Prerequisites** | Environment audit | **ACTION REQUIRED AT DEPLOY** | Provision paid/billed Gemini API tier for workload SLA, set `DJANGO_ENV=production` secrets/HTTPS flags via secret manager, and plan `pgvector/pgvector:pg17` upgrade for scale.
