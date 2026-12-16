#!/usr/bin/env python3
"""Load test POST /voucher/get with persistent connections and rotating voucher IDs."""

from __future__ import annotations

import argparse
import concurrent.futures
import datetime as dt
import http.client
import json
import math
import pathlib
import statistics
import threading
import time
import urllib.parse


def percentile(values: list[float], p: float) -> float:
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, math.ceil(len(ordered) * p / 100) - 1))
    return ordered[index]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8085")
    parser.add_argument("--voucher-ids", required=True, help="Comma-separated voucher IDs")
    parser.add_argument("--requests", type=int, default=20_000)
    parser.add_argument("--concurrency", type=int, default=200)
    parser.add_argument("--ramp-up-seconds", type=float, default=10)
    parser.add_argument("--warmup-seconds", type=float, default=30)
    parser.add_argument("--label", default="voucher-cache")
    parser.add_argument("--output-root", default="")
    args = parser.parse_args()
    voucher_ids = [value.strip() for value in args.voucher_ids.split(",") if value.strip()]
    if not voucher_ids:
        parser.error("at least one voucher ID is required")
    if args.requests < 1 or args.concurrency < 1:
        parser.error("requests and concurrency must be positive")

    target = urllib.parse.urlsplit(args.base_url)
    connection_type = (
        http.client.HTTPSConnection if target.scheme == "https" else http.client.HTTPConnection
    )
    port = target.port or (443 if target.scheme == "https" else 80)
    payloads = [json.dumps({"voucherId": value}).encode("utf-8") for value in voucher_ids]
    headers = {"Accept": "application/json", "Content-Type": "application/json"}

    def execute(connection: http.client.HTTPConnection, sequence: int):
        started = time.perf_counter()
        try:
            connection.request("POST", "/voucher/get", body=payloads[sequence % len(payloads)], headers=headers)
            response = connection.getresponse()
            payload = json.loads(response.read().decode("utf-8"))
            elapsed = (time.perf_counter() - started) * 1000
            valid = response.status == 200 and payload.get("success") is True and payload.get("data") is not None
            return elapsed, valid, connection
        except (OSError, http.client.HTTPException, json.JSONDecodeError):
            connection.close()
            connection = connection_type(target.hostname, port, timeout=15)
            return (time.perf_counter() - started) * 1000, False, connection

    if args.warmup_seconds > 0:
        deadline = time.perf_counter() + args.warmup_seconds

        def warmup_worker(worker_index: int):
            connection = connection_type(target.hostname, port, timeout=15)
            sequence = worker_index
            completed = errors = 0
            while time.perf_counter() < deadline:
                _, valid, connection = execute(connection, sequence)
                completed += 1
                errors += 0 if valid else 1
                sequence += args.concurrency
            connection.close()
            return completed, errors

        with concurrent.futures.ThreadPoolExecutor(max_workers=args.concurrency) as pool:
            warmup = list(pool.map(warmup_worker, range(args.concurrency)))
        print(
            f"Warm-up: {sum(x[0] for x in warmup)} requests; errors={sum(x[1] for x in warmup)} (excluded)",
            flush=True,
        )

    next_sequence = 0
    sequence_lock = threading.Lock()

    def load_worker(worker_index: int):
        nonlocal next_sequence
        if args.ramp_up_seconds > 0 and args.concurrency > 1:
            time.sleep(args.ramp_up_seconds * worker_index / (args.concurrency - 1))
        connection = connection_type(target.hostname, port, timeout=15)
        samples = []
        while True:
            with sequence_lock:
                if next_sequence >= args.requests:
                    break
                sequence = next_sequence
                next_sequence += 1
            elapsed, valid, connection = execute(connection, sequence)
            samples.append((elapsed, valid))
        connection.close()
        return samples

    started = time.perf_counter()
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        results = list(pool.map(load_worker, range(args.concurrency)))
    duration = time.perf_counter() - started
    samples = [sample for worker_samples in results for sample in worker_samples]
    latencies = [sample[0] for sample in samples]
    errors = sum(1 for sample in samples if not sample[1])
    summary = {
        "generatedAt": dt.datetime.now(dt.timezone.utc).astimezone().isoformat(),
        "label": args.label,
        "target": args.base_url + "/voucher/get",
        "parameters": {
            "voucherIds": voucher_ids,
            "requests": args.requests,
            "concurrency": args.concurrency,
            "rampUpSeconds": args.ramp_up_seconds,
            "warmupSeconds": args.warmup_seconds,
        },
        "results": {
            "throughputRps": round(args.requests / duration, 2),
            "averageMs": round(statistics.fmean(latencies), 2),
            "p50Ms": round(percentile(latencies, 50), 2),
            "p95Ms": round(percentile(latencies, 95), 2),
            "p99Ms": round(percentile(latencies, 99), 2),
            "maxMs": round(max(latencies), 2),
            "errors": errors,
            "errorRatePercent": round(errors * 100 / args.requests, 3),
        },
    }
    script_dir = pathlib.Path(__file__).resolve().parent
    output_root = pathlib.Path(args.output_root) if args.output_root else script_dir / "results" / "voucher-cache"
    run_dir = output_root / dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    run_dir.mkdir(parents=True, exist_ok=False)
    (run_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    result = summary["results"]
    (run_dir / "summary.md").write_text(
        f"""# HMDP voucher-cache benchmark

- Label: {args.label}
- Vouchers: {len(voucher_ids)}
- Requests / concurrency: {args.requests} / {args.concurrency}
- Warm-up / ramp-up: {args.warmup_seconds:g}s / {args.ramp_up_seconds:g}s

| QPS | Avg | P95 | P99 | Errors |
|---:|---:|---:|---:|---:|
| {result['throughputRps']} | {result['averageMs']} ms | {result['p95Ms']} ms | {result['p99Ms']} ms | {result['errorRatePercent']}% |
""",
        encoding="utf-8",
    )
    print(
        f"{args.label}: {result['throughputRps']} req/s; avg={result['averageMs']} ms; "
        f"P95={result['p95Ms']} ms; errors={result['errorRatePercent']}%",
        flush=True,
    )
    print(f"Summary: {run_dir / 'summary.md'}", flush=True)
    return 0 if errors == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
