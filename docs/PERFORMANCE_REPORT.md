# Performance, Scalability & Benchmark Report

**Project:** Django SaaS Foundation Boilerplate
**Benchmark Suite:** `scripts/benchmark_concurrency_and_routing.py` & `scripts/benchmark_performance.py`
**Test Date:** November 2026
**Execution Environment:** Isolated Local Test Environment (No production load)

---

## 1. Hardware & Test Configuration

| Attribute | Specification |
| :--- | :--- |
| **CPU Model** | Intel(R) Core(TM) i7-8665U CPU @ 1.90GHz |
| **Cores / Threads** | 4 Physical Cores / 8 Logical Processors |
| **Total System RAM** | 16.0 GB (16,482,264 KB) |
| **Operating System** | Microsoft Windows 11 Pro (Build 26100) |
| **Python Runtime** | Python 3.13.17 (64-bit) |
| **Django Framework** | Django 5.2.18 |
| **Database Server** | PostgreSQL 17.4-1 (Local Service, port 5432) |
| **Cache / Broker** | Redis 7 / LocMemCache |

---

## 2. Benchmark Summary Results

All benchmarks executed against live PostgreSQL 17 databases with realistic relational schemas, foreign keys, and multi-tenant data structures.

| Benchmark Target | Workload / Concurrency | Throughput | Latency p50 | Latency p95 | Latency p99 | Queries per Op |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **Tenant Context Switching** | 2,000 iterations (5 tenants) | **398,398.4 ops/s** | **0.0022 ms** | **0.0023 ms** | **0.0024 ms** | 0 queries |
| **Request Correlation Tracing** | 1,000 iterations | **42,625.2 ops/s** | **0.0200 ms** | **0.0380 ms** | **0.0530 ms** | 0 queries |
| **Universal Quota Check (in-memory)**| 1,000 iterations | **1,323.9 ops/s** | **0.6320 ms** | **0.9310 ms** | **1.2260 ms** | 1 query |
| **Universal Quota Check (Concurrent)**| 1,000 checks (20 worker threads) | **294.3 req/s** | **38.740 ms** | **67.516 ms** | **83.418 ms** | 1 query |
| **Multi-Tenant API Request** | 500 requests (25 concurrent workers)| **60.4 req/s** | **342.365 ms**| **1,139.66 ms**| **1,567.85 ms**| 3 queries |
| **Transactional Outbox Emission** | 100 event inserts | **842.2 events/s** | **1.0850 ms** | **1.8640 ms** | **4.7180 ms** | 1 query |
| **Outbox Batch Dispatch Task** | 100 batch dispatch | **658.1 events/s** | **1.8200 ms** | **2.4500 ms** | **4.9000 ms** | Bulk update |

**Overall Error Rate Across All Concurrent Benchmarks:** **0.0%** (0 failed requests).

---

## 3. In-Depth Analysis

### 3.1 Tenant Database Routing Overhead
A primary architectural question for separate-database multi-tenancy is the routing overhead introduced by switching database aliases per request.
- Measured latency for `with tenant_context(alias):`: **0.0022 ms** (2.2 microseconds).
- Throughput: **~400,000 ops/second**.
- *Finding:* Because routing relies on thread-local `ContextVar` pointer updates without re-instantiating connection pools, database routing overhead is practically zero (< 0.01% of total request cycle).

### 3.2 Universal Quota Enforcement Under High Concurrency
The universal quota engine (`quota_registry.check_quota()`) enforces subscription limits (e.g. project limits, contact limits, user limits) before database write operations commit.
- In-memory single-thread throughput: **1,323.9 ops/second** with sub-millisecond p50 (0.632 ms).
- Under 20 concurrent threads hammering quota checks against PostgreSQL 17: **294.3 req/second**, with p95 under 68 ms and **0 race condition errors**.
- *Finding:* Django's `select_for_update()` transaction locks effectively prevent quota bypass anomalies during concurrent write bursts.

### 3.3 Concurrent Multi-Tenant API Throughput
Simulated 25 concurrent worker threads sending authenticated requests to 5 distinct tenant endpoints simultaneously.
- Throughput: **60.4 requests/second** on a single 4-core workstation running both the API test harness and the PostgreSQL database engine.
- Latency: p50 of 342 ms, p95 of 1.14s under sustained 25-worker load.
- Error rate: **0.0%**. No cross-tenant database locking or contention occurred.

### 3.4 Transactional Outbox Pattern
The transactional outbox pattern guarantees that event emission (`emit_outbox_event`) executes inside the caller's active database transaction.
- Emission throughput: **842.2 events/second** (1.08 ms p50).
- Asynchronous batch dispatch (`dispatch_outbox_events`): **658.1 events/second** utilizing `select_for_update(skip_locked=True)`, which prevents worker collision across distributed Celery workers.

### 3.5 Database Connection Pool & Resource Hygiene
- Active database aliases monitored during concurrency: 3-6 aliases.
- Verified that calling `connections.close_all()` completely resets the active pool to **0 open sockets**.
- Background Celery tasks wrap execution in `close_old_connections()`, preventing connection leakage over long-running worker processes.

---

## 4. Architectural Bottlenecks & Scaling Recommendations

1. **Connection Pooling via PgBouncer:**
   - *Current State:* Django manages dynamic database connections per tenant alias. In high-tenant environments (e.g. 1,000+ tenants), opening connections to hundreds of distinct PostgreSQL databases can exhaust PostgreSQL `max_connections`.
   - *Recommendation:* Deploy PgBouncer in transaction pooling mode in front of PostgreSQL cluster.
2. **Read Replica Routing:**
   - For read-heavy workloads (analytics dashboards, project listings), route `GET` queries to a PostgreSQL read replica using Django's database router `db_for_read()`.
3. **Redis Query Caching:**
   - Cache static plan metadata and organization membership lookups in Redis (`DJANGO_CACHE_URL`) with a 5-minute TTL to reduce repeated `auth_user` and `tenants_membership` queries.
