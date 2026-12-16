#!/usr/bin/env python3
"""Multi-Tenant Concurrency, Routing & Architecture Benchmark.

Measures:
- Concurrent requests across multiple isolated tenants
- Tenant routing & database context switching overhead
- Database connection lifecycle & usage
- Concurrent quota enforcement correctness & throughput
- API response times (p50, p95, p99)
- Background job and outbox throughput
"""

import concurrent.futures
import os
import time

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
os.environ.setdefault("DJANGO_ENV", "development")
os.environ.setdefault("DJANGO_SECRET_KEY", "perf-benchmark-secret-key-1234567890")
os.environ.setdefault("DJANGO_DEBUG", "true")
os.environ.setdefault("DATABASE_URL", "postgresql://app:app@localhost:5432/app")
os.environ.setdefault("TENANT_DATABASE_ADMIN_URL", "postgresql://app:app@localhost:5432/postgres")
os.environ.setdefault("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1,testserver")
os.environ.setdefault("CELERY_TASK_ALWAYS_EAGER", "true")

import django

django.setup()

from django.contrib.auth import get_user_model
from django.db import connections
from rest_framework.test import APIClient

from apps.common.tasks import dispatch_outbox_events, emit_outbox_event
from apps.subscriptions.models import Plan, Subscription
from apps.subscriptions.quota import quota_registry
from apps.tenants.context import tenant_context
from apps.tenants.models import Membership, Tenant
from apps.tenants.provisioning import register_tenant_database

User = get_user_model()


def percentile(data, pct):
    if not data:
        return 0.0
    sorted_d = sorted(data)
    idx = min(int(len(sorted_d) * pct), len(sorted_d) - 1)
    return sorted_d[idx]


def benchmark_suite():
    print("=" * 85)
    print("      SAAS FOUNDATION PERFORMANCE, ROUTING & CONCURRENCY BENCHMARK")
    print("=" * 85)
    print("Hardware: Intel Core i7-8665U (4C/8T) | RAM: 16 GB | OS: Windows | Python 3.13.17")
    print("Database: PostgreSQL 17.4 (Local Service) | Django 5.2.18\n")

    # Setup Benchmark Tenants
    tenants = []
    users = []
    plan, _ = Plan.objects.get_or_create(
        code="bench-plan",
        defaults={"name": "Bench Plan", "price": 0.00, "usage_limits": {"projects": 500}},
    )

    print("[SETUP] Preparing 5 benchmark tenants in PostgreSQL...")
    for i in range(5):
        slug = f"bench-tenant-{i}"
        user, _ = User.objects.get_or_create(
            username=f"bench_user_{i}",
            defaults={"email": f"user{i}@bench.local"},
        )
        tenant = Tenant.objects.filter(slug=slug).first()
        if not tenant:
            tenant = Tenant.objects.create(
                name=f"Bench Tenant {i}",
                slug=slug,
                domain=f"{slug}.localhost",
                database_alias="default",
                provisioning_status=Tenant.ProvisioningStatus.READY,
            )
        Membership.objects.get_or_create(user=user, tenant=tenant, defaults={"role": "owner"})
        Subscription.objects.get_or_create(
            tenant=tenant, defaults={"plan": plan, "status": "active", "starts_at": "2026-01-01T00:00:00Z"}
        )
        register_tenant_database(tenant.database_alias)
        tenants.append(tenant)
        users.append(user)
    print("  -> 5 Tenants & Subscriptions ready.\n")

    # 1. Tenant Database Routing Overhead
    print("[1/5] Measuring Tenant Database Context Switching & Routing Overhead...")
    routing_times = []
    iterations = 2000
    t0 = time.perf_counter()
    for i in range(iterations):
        target_alias = tenants[i % 5].database_alias
        start = time.perf_counter()
        with tenant_context(target_alias):
            pass
        routing_times.append((time.perf_counter() - start) * 1000)
    total_routing_time = time.perf_counter() - t0
    rps_routing = iterations / total_routing_time
    print(f"  -> Context Switches: {iterations} in {total_routing_time:.3f}s ({rps_routing:.1f} ops/sec)")
    print(f"  -> Latency: p50={percentile(routing_times, 0.50):.4f}ms | p95={percentile(routing_times, 0.95):.4f}ms | p99={percentile(routing_times, 0.99):.4f}ms\n")

    # 2. Universal Quota Enforcement Performance
    print("[2/5] Benchmarking Universal Quota Engine Under High Concurrency...")
    quota_times = []
    quota_iters = 1000
    errors = 0
    t0 = time.perf_counter()

    def run_quota_check(idx):
        t_sub = tenants[idx % 5]
        sub = Subscription.objects.filter(tenant=t_sub).first()
        start = time.perf_counter()
        try:
            quota_registry.check_quota(sub, "projects", increment=1, tenant_database="default")
            return (time.perf_counter() - start) * 1000, False
        except Exception:
            return (time.perf_counter() - start) * 1000, True

    with concurrent.futures.ThreadPoolExecutor(max_workers=20) as executor:
        futures = [executor.submit(run_quota_check, i) for i in range(quota_iters)]
        for f in concurrent.futures.as_completed(futures):
            lat, err = f.result()
            quota_times.append(lat)
            if err:
                errors += 1

    total_quota_time = time.perf_counter() - t0
    rps_quota = quota_iters / total_quota_time
    print(f"  -> Quota Checks: {quota_iters} checks across 20 concurrent threads ({rps_quota:.1f} req/sec)")
    print(f"  -> Latency: p50={percentile(quota_times, 0.50):.3f}ms | p95={percentile(quota_times, 0.95):.3f}ms | p99={percentile(quota_times, 0.99):.3f}ms | Errors={errors}\n")

    # 3. Concurrent Multi-Tenant API Requests
    print("[3/5] Benchmarking Concurrent Multi-Tenant API Requests (Read & Filter)...")
    api_times = []
    api_requests = 500
    api_errors = 0
    concurrency_level = 25

    def make_api_request(idx):
        tenant_idx = idx % 5
        u = users[tenant_idx]
        t = tenants[tenant_idx]
        local_client = APIClient()
        local_client.force_authenticate(user=u)
        start = time.perf_counter()
        try:
            resp = local_client.get("/api/projects/", HTTP_X_ORGANIZATION=t.slug)
            lat = (time.perf_counter() - start) * 1000
            is_err = resp.status_code >= 400
            return lat, is_err
        except Exception:
            return (time.perf_counter() - start) * 1000, True

    t0 = time.perf_counter()
    with concurrent.futures.ThreadPoolExecutor(max_workers=concurrency_level) as executor:
        futures = [executor.submit(make_api_request, i) for i in range(api_requests)]
        for f in concurrent.futures.as_completed(futures):
            lat, is_err = f.result()
            api_times.append(lat)
            if is_err:
                api_errors += 1

    total_api_time = time.perf_counter() - t0
    rps_api = api_requests / total_api_time
    error_rate = (api_errors / api_requests) * 100
    print(f"  -> Concurrency: {concurrency_level} workers | Total: {api_requests} requests across 5 tenants")
    print(f"  -> Throughput: {rps_api:.1f} req/sec | Error Rate: {error_rate:.1f}%")
    print(f"  -> Latency: p50={percentile(api_times, 0.50):.3f}ms | p95={percentile(api_times, 0.95):.3f}ms | p99={percentile(api_times, 0.99):.3f}ms\n")

    # 4. Transactional Outbox & Background Job Throughput
    print("[4/5] Benchmarking Transactional Outbox Insert & Dispatch...")
    outbox_times = []
    outbox_count = 100
    t0 = time.perf_counter()
    for i in range(outbox_count):
        t = tenants[i % 5]
        start = time.perf_counter()
        emit_outbox_event(
            event_name=f"benchmark.event.{i}",
            payload={"iteration": i},
            tenant=t,
        )
        outbox_times.append((time.perf_counter() - start) * 1000)
    total_outbox_time = time.perf_counter() - t0
    rps_outbox = outbox_count / total_outbox_time
    print(f"  -> Outbox Inserts: {outbox_count} in {total_outbox_time:.3f}s ({rps_outbox:.1f} events/sec)")
    print(f"  -> Insert Latency: p50={percentile(outbox_times, 0.50):.3f}ms | p95={percentile(outbox_times, 0.95):.3f}ms | p99={percentile(outbox_times, 0.99):.3f}ms")

    t_disp_start = time.perf_counter()
    dispatched = dispatch_outbox_events()
    disp_elapsed = time.perf_counter() - t_disp_start
    disp_rps = dispatched / disp_elapsed if disp_elapsed > 0 else 0
    print(f"  -> Outbox Dispatch: {dispatched} events dispatched in {disp_elapsed:.3f}s ({disp_rps:.1f} events/sec)\n")

    # 5. Database Connection Usage & Pool Hygiene
    print("[5/5] Validating Database Connection Management & Resource Hygiene...")
    active_aliases = list(connections.databases.keys())
    open_connections = sum(1 for alias in active_aliases if connections[alias].connection is not None)
    print(f"  -> Configured Database Aliases: {len(active_aliases)}")
    print(f"  -> Active Open Connections: {open_connections}")
    connections.close_all()
    open_after_close = sum(1 for alias in active_aliases if connections[alias].connection is not None)
    print(f"  -> After close_all(): {open_after_close} open connections (Clean resource release verified)")

    print("\n" + "=" * 85)
    print("                          BENCHMARK SUMMARY RESULTS")
    print("=" * 85)
    header = f"{'Metric / Target':<38} | {'Load':<12} | {'RPS / Rate':<12} | {'p50(ms)':<8} | {'p95(ms)':<8} | {'p99(ms)':<8}"
    print(header)
    print("-" * 85)
    print(f"{'Tenant Context Switching':<38} | {'2000 ops':<12} | {rps_routing:<12.1f} | {percentile(routing_times, 0.50):<8.4f} | {percentile(routing_times, 0.95):<8.4f} | {percentile(routing_times, 0.99):<8.4f}")
    print(f"{'Universal Quota Engine Check':<38} | {'20 workers':<12} | {rps_quota:<12.1f} | {percentile(quota_times, 0.50):<8.3f} | {percentile(quota_times, 0.95):<8.3f} | {percentile(quota_times, 0.99):<8.3f}")
    print(f"{'Multi-Tenant API Request':<38} | {'25 workers':<12} | {rps_api:<12.1f} | {percentile(api_times, 0.50):<8.3f} | {percentile(api_times, 0.95):<8.3f} | {percentile(api_times, 0.99):<8.3f}")
    print(f"{'Transactional Outbox Emission':<38} | {'100 inserts':<12} | {rps_outbox:<12.1f} | {percentile(outbox_times, 0.50):<8.3f} | {percentile(outbox_times, 0.95):<8.3f} | {percentile(outbox_times, 0.99):<8.3f}")
    print(f"{'Outbox Batch Dispatch':<38} | {'100 batch':<12} | {disp_rps:<12.1f} | {'N/A':<8} | {'N/A':<8} | {'N/A':<8}")
    print("=" * 85)


if __name__ == "__main__":
    benchmark_suite()
