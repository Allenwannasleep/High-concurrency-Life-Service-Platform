#!/usr/bin/env python3
"""Benchmark Redis-token authentication and verify ThreadLocal context isolation."""

from __future__ import annotations

import argparse
import concurrent.futures
import datetime as dt
import json
import math
import pathlib
import statistics
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request


def request_json(base_url: str, path: str, *, method: str = "GET", body=None, headers=None):
    data = None if body is None else json.dumps(body).encode("utf-8")
    request_headers = {"Accept": "application/json"}
    if data is not None:
        request_headers["Content-Type"] = "application/json"
    if headers:
        request_headers.update(headers)
    request = urllib.request.Request(
        urllib.parse.urljoin(base_url.rstrip("/") + "/", path.lstrip("/")),
        data=data,
        headers=request_headers,
        method=method,
    )
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            payload = json.loads(response.read().decode("utf-8"))
            return response.status, payload, (time.perf_counter() - started) * 1000
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            payload = {"success": False, "errorMsg": raw}
        return exc.code, payload, (time.perf_counter() - started) * 1000


def percentile(values: list[float], value: float) -> float:
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, math.ceil(len(ordered) * value / 100) - 1))
    return ordered[index]


def latency_stats(values: list[float]) -> dict:
    return {
        "averageMs": round(statistics.fmean(values), 2),
        "p50Ms": round(percentile(values, 50), 2),
        "p95Ms": round(percentile(values, 95), 2),
        "p99Ms": round(percentile(values, 99), 2),
        "maxMs": round(max(values), 2),
    }


def create_login(base_url: str, phone: str) -> dict:
    encoded = urllib.parse.urlencode({"phone": phone})
    status, code_result, _ = request_json(base_url, f"/user/code?{encoded}", method="POST")
    if status != 200 or not code_result.get("success") or not code_result.get("data"):
        raise RuntimeError(f"send code failed for {phone}: {code_result}")
    status, login_result, elapsed = request_json(
        base_url,
        "/user/login",
        method="POST",
        body={"phone": phone, "code": str(code_result["data"])},
    )
    if status != 200 or not login_result.get("success") or not login_result.get("data"):
        raise RuntimeError(f"login failed for {phone}: {login_result}")
    token = str(login_result["data"])
    status, me_result, _ = request_json(
        base_url, "/user/me", headers={"authorization": token}
    )
    if status != 200 or not me_result.get("success") or not me_result.get("data"):
        raise RuntimeError(f"identity lookup failed for {phone}: {me_result}")
    return {
        "phone": phone,
        "token": token,
        "userId": str(me_result["data"]["id"]),
        "loginMs": elapsed,
    }


def redis_integer(redis_cli: str, *arguments: str) -> int:
    completed = subprocess.run(
        [redis_cli, *arguments], check=True, capture_output=True, text=True
    )
    return int(completed.stdout.strip())


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8085")
    parser.add_argument("--users", type=int, default=20)
    parser.add_argument("--requests", type=int, default=2000)
    parser.add_argument("--concurrency", type=int, default=50)
    parser.add_argument("--warmup-seconds", type=float, default=0)
    parser.add_argument("--ramp-up-seconds", type=float, default=0)
    parser.add_argument(
        "--redis-cli", default=r"C:\software\redis\redis-cli.exe"
    )
    parser.add_argument("--output-root", default="")
    args = parser.parse_args()
    if args.users < 1 or args.requests < 1 or args.concurrency < 1:
        parser.error("users, requests, and concurrency must be positive")
    if args.warmup_seconds < 0 or args.ramp_up_seconds < 0:
        parser.error("warmup-seconds and ramp-up-seconds cannot be negative")

    script_dir = pathlib.Path(__file__).resolve().parent
    output_root = pathlib.Path(args.output_root) if args.output_root else script_dir / "results" / "auth"
    run_dir = output_root / dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    run_dir.mkdir(parents=True, exist_ok=False)

    phone_seed = int(time.time() * 1000) % 100_000_000
    phones = [f"139{(phone_seed + index) % 100_000_000:08d}" for index in range(args.users)]
    print(f"Preparing {args.users} authenticated users ...", flush=True)
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(12, args.users)) as pool:
        identities = list(pool.map(lambda phone: create_login(args.base_url, phone), phones))

    def validate_identity(sequence: int):
        identity = identities[sequence % len(identities)]
        status, payload, elapsed = request_json(
            args.base_url,
            "/user/me",
            headers={"authorization": identity["token"]},
        )
        actual_id = str((payload.get("data") or {}).get("id", ""))
        valid = status == 200 and payload.get("success") is True and actual_id == identity["userId"]
        return elapsed, valid, identity["userId"], actual_id

    if args.warmup_seconds > 0:
        print(f"Warming up for {args.warmup_seconds:g} seconds (samples excluded) ...", flush=True)
        deadline = time.perf_counter() + args.warmup_seconds

        def warmup_worker(worker_index: int):
            sequence = worker_index
            completed = 0
            while time.perf_counter() < deadline:
                validate_identity(sequence)
                sequence += args.concurrency
                completed += 1
            return completed

        with concurrent.futures.ThreadPoolExecutor(max_workers=args.concurrency) as pool:
            warmup_counts = list(pool.map(warmup_worker, range(args.concurrency)))
        print(f"Warm-up completed: {sum(warmup_counts)} requests", flush=True)

    print(
        f"Running {args.requests} identity checks at concurrency {args.concurrency}, "
        f"ramp-up {args.ramp_up_seconds:g}s ...",
        flush=True,
    )
    next_sequence = 0
    sequence_lock = threading.Lock()

    def load_worker(worker_index: int):
        nonlocal next_sequence
        if args.ramp_up_seconds > 0 and args.concurrency > 1:
            time.sleep(args.ramp_up_seconds * worker_index / (args.concurrency - 1))
        worker_samples = []
        while True:
            with sequence_lock:
                if next_sequence >= args.requests:
                    break
                sequence = next_sequence
                next_sequence += 1
            worker_samples.append(validate_identity(sequence))
        return worker_samples

    started = time.perf_counter()
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        worker_results = list(pool.map(load_worker, range(args.concurrency)))
    duration = time.perf_counter() - started
    samples = [sample for worker_samples in worker_results for sample in worker_samples]

    token = identities[0]["token"]
    token_key = f"login:token:{token}"
    ttl_original = redis_integer(args.redis_cli, "TTL", token_key)
    redis_integer(args.redis_cli, "EXPIRE", token_key, "60")
    ttl_before_request = redis_integer(args.redis_cli, "TTL", token_key)
    status, payload, _ = request_json(
        args.base_url, "/user/me", headers={"authorization": token}
    )
    ttl_after_request = redis_integer(args.redis_cli, "TTL", token_key)
    renewal_verified = (
        status == 200
        and payload.get("success") is True
        and ttl_before_request <= 60
        and ttl_after_request > ttl_before_request
    )

    latencies = [sample[0] for sample in samples]
    mismatches = [
        {"expected": sample[2], "actual": sample[3]}
        for sample in samples
        if not sample[1]
    ]
    summary = {
        "generatedAt": dt.datetime.now(dt.timezone.utc).astimezone().isoformat(),
        "target": args.base_url,
        "parameters": {
            "users": args.users,
            "requests": args.requests,
            "concurrency": args.concurrency,
            "warmupSeconds": args.warmup_seconds,
            "rampUpSeconds": args.ramp_up_seconds,
        },
        "loginSetup": latency_stats([identity["loginMs"] for identity in identities]),
        "identityChecks": {
            **latency_stats(latencies),
            "throughputRps": round(args.requests / duration, 2),
            "successful": args.requests - len(mismatches),
            "errorsOrContextMismatches": len(mismatches),
            "errorRatePercent": round(len(mismatches) * 100 / args.requests, 3),
        },
        "threadLocalIsolationVerified": len(mismatches) == 0,
        "automaticRenewal": {
            "verified": renewal_verified,
            "ttlOriginalSeconds": ttl_original,
            "ttlBeforeRequestSeconds": ttl_before_request,
            "ttlAfterRequestSeconds": ttl_after_request,
        },
        "mismatchExamples": mismatches[:10],
    }
    (run_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    checks = summary["identityChecks"]
    markdown = f"""# HMDP authentication benchmark

- Target: {args.base_url}
- Users/tokens: {args.users}
- Requests: {args.requests}
- Concurrency: {args.concurrency}
- Warm-up: {args.warmup_seconds:g} seconds (excluded)
- Ramp-up: {args.ramp_up_seconds:g} seconds

| Metric | Value |
|---|---:|
| Throughput | {checks['throughputRps']} req/s |
| Average latency | {checks['averageMs']} ms |
| P95 latency | {checks['p95Ms']} ms |
| P99 latency | {checks['p99Ms']} ms |
| Error/context mismatch rate | {checks['errorRatePercent']}% |
| ThreadLocal identity isolation | {summary['threadLocalIsolationVerified']} |
| Token TTL renewal | {renewal_verified} ({ttl_before_request}s -> {ttl_after_request}s) |

The load rotates across distinct Redis tokens and verifies that every `/user/me` response returns the user ID associated with that request's token. Before the renewal check, only the selected benchmark token is temporarily shortened to 60 seconds.
"""
    (run_dir / "summary.md").write_text(markdown, encoding="utf-8")
    print(
        f"Auth throughput: {checks['throughputRps']} req/s; P95: {checks['p95Ms']} ms; "
        f"errors/mismatches: {checks['errorRatePercent']}%",
        flush=True,
    )
    print(
        f"TTL renewal: {ttl_before_request}s -> {ttl_after_request}s; verified={renewal_verified}",
        flush=True,
    )
    print(f"Summary: {run_dir / 'summary.md'}", flush=True)
    return 0 if len(mismatches) == 0 and renewal_verified else 2


if __name__ == "__main__":
    raise SystemExit(main())
