"""Run a bounded read-only load test against an existing local API."""

import argparse
import concurrent.futures
import ctypes
import http.client
import json
import math
import os
import statistics
import sys
import threading
import time
from collections import Counter, defaultdict
from urllib.parse import urlsplit

ENDPOINTS = (
    ("health", "/api/health/"),
    ("organizations", "/api/organizations/"),
    ("projects", "/api/projects/"),
    ("subscription", "/api/subscription/"),
    ("usage", "/api/subscription/usage/"),
    ("plans", "/api/plans/"),
)


class APIClient:
    def __init__(self, base_url):
        parsed = urlsplit(base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError("--base-url must be an HTTP(S) URL with a hostname")
        connection = (
            http.client.HTTPSConnection
            if parsed.scheme == "https"
            else http.client.HTTPConnection
        )
        self.connection = connection(parsed.hostname, parsed.port, timeout=15)
        self.base_path = parsed.path.rstrip("/")

    def request(self, path, *, token, organization, host):
        headers = {
            "Authorization": f"Bearer {token}",
            "X-Organization": organization,
            "Host": host,
        }
        started = time.perf_counter()
        try:
            self.connection.request("GET", f"{self.base_path}{path}", headers=headers)
            response = self.connection.getresponse()
            response.read()
            return response.status, (time.perf_counter() - started) * 1000
        except (http.client.HTTPException, OSError, TimeoutError):
            self.connection.close()
            return 0, (time.perf_counter() - started) * 1000


def percentile(samples, value):
    ordered = sorted(samples)
    if not ordered:
        return 0.0
    index = max(0, min(len(ordered) - 1, math.ceil(len(ordered) * value) - 1))
    return ordered[index]


def process_snapshot(pid):
    if sys.platform == "win32":
        class FileTime(ctypes.Structure):
            _fields_ = [("low", ctypes.c_ulong), ("high", ctypes.c_ulong)]

        class MemoryCounters(ctypes.Structure):
            _fields_ = [
                ("cb", ctypes.c_ulong),
                ("page_fault_count", ctypes.c_ulong),
                ("peak_working_set_size", ctypes.c_size_t),
                ("working_set_size", ctypes.c_size_t),
                ("quota_peak_paged_pool_usage", ctypes.c_size_t),
                ("quota_paged_pool_usage", ctypes.c_size_t),
                ("quota_peak_non_paged_pool_usage", ctypes.c_size_t),
                ("quota_non_paged_pool_usage", ctypes.c_size_t),
                ("pagefile_usage", ctypes.c_size_t),
                ("peak_pagefile_usage", ctypes.c_size_t),
            ]

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        psapi = ctypes.WinDLL("psapi", use_last_error=True)
        kernel.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
        kernel.OpenProcess.restype = ctypes.c_void_p
        kernel.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel.CloseHandle.restype = ctypes.c_int
        handle = kernel.OpenProcess(0x0400 | 0x0010, False, pid)
        if not handle:
            return None
        try:
            created, exited, kernel_time, user_time = FileTime(), FileTime(), FileTime(), FileTime()
            counters = MemoryCounters()
            counters.cb = ctypes.sizeof(counters)
            kernel.GetProcessTimes.argtypes = [
                ctypes.c_void_p,
                ctypes.POINTER(FileTime),
                ctypes.POINTER(FileTime),
                ctypes.POINTER(FileTime),
                ctypes.POINTER(FileTime),
            ]
            kernel.GetProcessTimes.restype = ctypes.c_int
            psapi.GetProcessMemoryInfo.argtypes = [
                ctypes.c_void_p,
                ctypes.POINTER(MemoryCounters),
                ctypes.c_ulong,
            ]
            psapi.GetProcessMemoryInfo.restype = ctypes.c_int
            if not kernel.GetProcessTimes(
                handle,
                ctypes.byref(created),
                ctypes.byref(exited),
                ctypes.byref(kernel_time),
                ctypes.byref(user_time),
            ) or not psapi.GetProcessMemoryInfo(
                handle, ctypes.byref(counters), ctypes.sizeof(counters)
            ):
                return None

            def filetime_seconds(value):
                return ((value.high << 32) | value.low) / 10_000_000

            return (
                filetime_seconds(kernel_time) + filetime_seconds(user_time),
                counters.working_set_size / (1024 * 1024),
            )
        finally:
            kernel.CloseHandle(handle)
    if sys.platform.startswith("linux"):
        try:
            stat = open(f"/proc/{pid}/stat", encoding="utf-8").read()
            fields = stat[stat.rfind(")") + 2 :].split()
            cpu_seconds = (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK")
            with open(f"/proc/{pid}/status", encoding="utf-8") as status_file:
                rss_kib = next(
                    int(line.split()[1])
                    for line in status_file
                    if line.startswith("VmRSS:")
                )
            return cpu_seconds, rss_kib / 1024
        except (OSError, StopIteration, ValueError):
            return None
    return None


class ProcessSampler:
    def __init__(self, pid):
        self.pid = pid
        self.stop = threading.Event()
        self.baseline = None
        self.peak_memory_mb = None
        self.cpu_percent = None

    def __enter__(self):
        if self.pid:
            self.started = time.monotonic()
            self.baseline = process_snapshot(self.pid)
            self.peak_memory_mb = self.baseline[1] if self.baseline else None
            self.thread = threading.Thread(target=self._sample, daemon=True)
            self.thread.start()
        return self

    def _sample(self):
        while not self.stop.wait(0.2):
            snapshot = process_snapshot(self.pid)
            if snapshot:
                self.peak_memory_mb = max(self.peak_memory_mb or 0, snapshot[1])

    def __exit__(self, *_):
        if not self.pid:
            return
        self.stop.set()
        self.thread.join()
        final = process_snapshot(self.pid)
        if self.baseline and final:
            elapsed = time.monotonic() - self.started
            cpu_seconds = final[0] - self.baseline[0]
            self.cpu_percent = max(0, cpu_seconds * 100 / elapsed) if elapsed else 0
            self.peak_memory_mb = max(self.peak_memory_mb or 0, final[1])


def run_level(args, level, tokens):
    started = time.monotonic()
    deadline = started + args.ramp_seconds + args.duration
    ready = threading.Barrier(level)
    latencies = []
    statuses = Counter()
    endpoint_latencies = defaultdict(list)
    lock = threading.Lock()

    def user_loop(user_index):
        token = tokens[user_index]
        client = APIClient(args.base_url)
        local_latencies = []
        local_statuses = Counter()
        local_endpoint_latencies = defaultdict(list)
        ready.wait(timeout=30)
        time.sleep(args.ramp_seconds * user_index / level)
        endpoint_index = user_index % len(ENDPOINTS)
        while time.monotonic() < deadline:
            endpoint_name, path = ENDPOINTS[endpoint_index]
            endpoint_index = (endpoint_index + 1) % len(ENDPOINTS)
            status, elapsed = client.request(
                path,
                token=token,
                organization=args.organization,
                host=args.host,
            )
            local_latencies.append(elapsed)
            local_statuses[status] += 1
            local_endpoint_latencies[endpoint_name].append(elapsed)
        client.connection.close()
        with lock:
            latencies.extend(local_latencies)
            statuses.update(local_statuses)
            for name, values in local_endpoint_latencies.items():
                endpoint_latencies[name].extend(values)

    started = time.perf_counter()
    with ProcessSampler(args.server_pid) as resources:
        with concurrent.futures.ThreadPoolExecutor(max_workers=level) as executor:
            futures = [executor.submit(user_loop, index) for index in range(level)]
            for future in futures:
                future.result()
    elapsed = time.perf_counter() - started

    errors = sum(count for status, count in statuses.items() if status == 0 or status >= 400)
    http_errors = sum(count for status, count in statuses.items() if status >= 400)
    transport_errors = statuses[0]
    total = sum(statuses.values())
    return {
        "concurrency": level,
        "ramp_seconds": args.ramp_seconds,
        "requests": total,
        "requests_per_second": total / elapsed if elapsed else 0,
        "successful_requests_per_second": (total - errors) / elapsed if elapsed else 0,
        "average_ms": statistics.fmean(latencies) if latencies else 0,
        "p95_ms": percentile(latencies, 0.95),
        "p99_ms": percentile(latencies, 0.99),
        "error_rate_percent": errors * 100 / total if total else 0,
        "http_error_rate_percent": http_errors * 100 / total if total else 0,
        "transport_failure_percent": transport_errors * 100 / total if total else 0,
        "statuses": dict(sorted(statuses.items())),
        "endpoint_average_ms": {
            name: statistics.fmean(values) for name, values in sorted(endpoint_latencies.items())
        },
        "server_cpu_percent_one_core": resources.cpu_percent,
        "server_peak_memory_mb": resources.peak_memory_mb,
        "elapsed_seconds": elapsed,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--tokens-file", required=True, help="JSON array of distinct user JWTs")
    parser.add_argument(
        "--organization", required=True, help="Tenant slug for tenant-scoped routes"
    )
    parser.add_argument("--host", required=True, help="Tenant domain sent in the Host header")
    parser.add_argument(
        "--server-pid", type=int, help="API process ID for external resource sampling"
    )
    parser.add_argument("--duration", type=int, default=10, help="Seconds at each concurrency")
    parser.add_argument(
        "--ramp-seconds", type=float, default=2, help="Seconds to ramp up to full concurrency"
    )
    parser.add_argument("--levels", default="50,100,250", help="Comma-separated concurrency levels")
    args = parser.parse_args()

    if args.duration < 1 or args.ramp_seconds < 0:
        parser.error("--duration must be positive and --ramp-seconds non-negative")
    try:
        tokens = json.loads(open(args.tokens_file, encoding="utf-8").read())
        levels = [int(value) for value in args.levels.split(",")]
    except (OSError, ValueError, json.JSONDecodeError) as error:
        parser.error(f"Cannot load tokens or concurrency levels: {error}")
    if (
        not isinstance(tokens, list)
        or not tokens
        or any(not isinstance(token, str) for token in tokens)
    ):
        parser.error("--tokens-file must contain a non-empty JSON array of JWT strings")
    if not levels or any(level < 1 for level in levels):
        parser.error("--levels must contain positive integers")
    if max(levels) > len(tokens):
        parser.error("Provide at least one distinct JWT per concurrent user")

    results = [run_level(args, level, tokens[:level]) for level in levels]
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
