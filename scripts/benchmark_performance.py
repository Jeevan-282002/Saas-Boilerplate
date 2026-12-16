#!/usr/bin/env python3
# ruff: noqa: E402, E501
"""Commercial-Grade Performance & Scalability Benchmark Suite.

Measures:
1. Multi-Tenant Database Query Overhead (query counts via CaptureQueriesContext)
2. Tenant Routing & Context Resolution Latency (p50, p95, p99)
3. Universal Quota Engine Throughput & Latency (RPS, p50, p95, p99)
4. Transactional Outbox Batch Processing Throughput
5. Dynamic Database Connection Registration & Switching Overhead

Usage:
    python scripts/benchmark_performance.py
"""

import os
import time

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
os.environ.setdefault("DJANGO_ENV", "development")
os.environ.setdefault("DJANGO_SECRET_KEY", "benchmark-secret-key-development")
os.environ.setdefault("DATABASE_URL", "postgresql://app:app@localhost:5432/app")
os.environ.setdefault("TENANT_DATABASE_ADMIN_URL", "postgresql://app:app@localhost:5432/postgres")
os.environ.setdefault("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1,testserver")

import django

django.setup()

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import RequestFactory
from django.test.utils import CaptureQueriesContext

from apps.common.middleware import RequestCorrelationMiddleware
from apps.common.tasks import dispatch_outbox_events, emit_outbox_event
from apps.subscriptions.models import Plan, Subscription
from apps.subscriptions.quota import quota_registry
from apps.tenants.context import tenant_context
from apps.tenants.models import Tenant
from apps.tenants.provisioning import register_tenant_database

User = get_user_model()


def calculate_percentiles(latencies_ms):
    if not latencies_ms:
        return 0.0, 0.0, 0.0
    sorted_lat = sorted(latencies_ms)
    n = len(sorted_lat)

    def p(pct):
        idx = min(int(n * pct), n - 1)
        return sorted_lat[idx]

    return p(0.50), p(0.95), p(0.99)


class PlatformBenchmarkSuite:
    def __init__(self):
        self.results = []
        self.factory = RequestFactory()

    def run_benchmark(self, name, iterations, func):
        print(f"Running benchmark: {name} ({iterations} iterations)...", end="", flush=True)
        latencies = []
        t_start = time.perf_counter()

        queries_count = None
        for i in range(iterations):
            t0 = time.perf_counter()
            if i == 0:
                with CaptureQueriesContext(connection) as queries:
                    func()
                queries_count = len(queries)
            else:
                func()
            t1 = time.perf_counter()
            latencies.append((t1 - t0) * 1000.0)

        total_time = time.perf_counter() - t_start
        rps = iterations / total_time if total_time > 0 else 0
        p50, p95, p99 = calculate_percentiles(latencies)

        print(f" DONE ({total_time:.2f}s, {rps:.1f} ops/sec)")
        self.results.append({
            "name": name,
            "iterations": iterations,
            "total_time_s": total_time,
            "rps": rps,
            "p50_ms": p50,
            "p95_ms": p95,
            "p99_ms": p99,
            "queries": queries_count or 0,
        })

    def print_report(self):
        print("\n" + "=" * 90)
        print("          SAAS PLATFORM PERFORMANCE & BENCHMARK REPORT")
        print("=" * 90)
        header = (
            f"{'Benchmark Target':<36} | {'Iters':<6} | {'Ops/Sec':<9} | "
            f"{'p50(ms)':<8} | {'p95(ms)':<8} | {'p99(ms)':<8} | {'Queries':<7}"
        )
        print(header)
        print("-" * 90)
        for r in self.results:
            row = (
                f"{r['name']:<36} | {r['iterations']:<6} | {r['rps']:<9.1f} | "
                f"{r['p50_ms']:<8.3f} | {r['p95_ms']:<8.3f} | {r['p99_ms']:<8.3f} | {r['queries']:<7}"
            )
            print(row)
        print("=" * 90 + "\n")


def setup_benchmark_data():
    user, _ = User.objects.get_or_create(
        username="bench_user",
        defaults={"email": "bench@example.com"},
    )

    plan = Plan.objects.filter(code="pro").first()
    if not plan:
        plan = Plan.objects.create(
            code="pro",
            name="Pro Plan",
            price=49.00,
            usage_limits={"projects": 1000, "contacts": 5000},
        )

    tenant = Tenant.objects.filter(slug="e2e-tech-corp").first()
    if not tenant:
        tenant = Tenant.objects.create(
            name="Bench Corp",
            slug="bench-corp",
            domain="bench.localhost",
            database_alias="default",
            provisioning_status=Tenant.ProvisioningStatus.READY,
        )

    sub = Subscription.objects.filter(tenant=tenant).first()
    if not sub:
        sub = Subscription.objects.create(
            tenant=tenant,
            plan=plan,
            status=Subscription.Status.ACTIVE,
            starts_at="2026-01-01T00:00:00Z",
        )

    register_tenant_database(tenant.database_alias)
    return user, tenant, sub


def main():
    user, tenant, sub = setup_benchmark_data()
    suite = PlatformBenchmarkSuite()

    from django.http import HttpResponse

    # 1. Quota Engine Check
    def bench_quota_check():
        quota_registry.check_quota(sub, "projects", increment=1, tenant_database=tenant.database_alias)

    suite.run_benchmark("Universal Quota Check (in-memory)", 1000, bench_quota_check)

    # 2. Correlation Middleware Overhead
    corr_mw = RequestCorrelationMiddleware(lambda r: HttpResponse("ok"))
    dummy_req = suite.factory.get("/")

    def bench_correlation_middleware():
        corr_mw(dummy_req)

    suite.run_benchmark("Request Correlation Tracing", 1000, bench_correlation_middleware)

    # 3. Tenant Context Switching
    def bench_tenant_context():
        with tenant_context(tenant.database_alias):
            pass

    suite.run_benchmark("Tenant Database Context Switching", 1000, bench_tenant_context)

    # 4. Outbox Event Emission
    def bench_outbox_emit():
        emit_outbox_event(
            event_name="benchmark.event",
            payload={"iter": 1},
            tenant=tenant,
        )

    suite.run_benchmark("Transactional Outbox Insert", 100, bench_outbox_emit)

    # 5. Outbox Batch Dispatch
    def bench_outbox_dispatch():
        dispatch_outbox_events()

    suite.run_benchmark("Outbox Dispatch Task", 10, bench_outbox_dispatch)

    suite.print_report()


if __name__ == "__main__":
    main()
