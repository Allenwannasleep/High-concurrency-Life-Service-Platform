#!/usr/bin/env python3
"""Benchmark the existing order-id router endpoint against dedicated historical rows."""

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


def percentile(values: list[float], p: float) -> float:
    values = sorted(values)
    return values[max(0, min(len(values) - 1, math.ceil(len(values) * p / 100) - 1))]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--token", required=True)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8085)
    parser.add_argument("--first-order-id", type=int, default=1_000_000_000)
    parser.add_argument("--order-count", type=int, default=100_000)
    parser.add_argument("--requests", type=int, default=10_000)
    parser.add_argument("--concurrency", type=int, default=100)
    parser.add_argument("--warmup-seconds", type=float, default=30)
    parser.add_argument("--ramp-up-seconds", type=float, default=10)
    parser.add_argument("--output-root", default="")
    args = parser.parse_args()
    headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "authorization": args.token,
    }

    def execute(connection: http.client.HTTPConnection, sequence: int):
        order_id = args.first_order_id + sequence % args.order_count
        body = json.dumps({"orderId": order_id}).encode("utf-8")
        started = time.perf_counter()
        try:
            connection.request(
                "POST", "/voucher-order/get/seckill/voucher/order-id", body=body, headers=headers
            )
            response = connection.getresponse()
            payload = json.loads(response.read().decode("utf-8"))
            valid = (
                response.status == 200
                and payload.get("success") is True
                and str(payload.get("data")) == str(order_id)
            )
            return (time.perf_counter() - started) * 1000, valid, connection
        except (OSError, http.client.HTTPException, json.JSONDecodeError):
            connection.close()
            connection = http.client.HTTPConnection(args.host, args.port, timeout=15)
            return (time.perf_counter() - started) * 1000, False, connection

    if args.warmup_seconds > 0:
        deadline = time.perf_counter() + args.warmup_seconds

        def warmup_worker(worker_index: int):
            connection = http.client.HTTPConnection(args.host, args.port, timeout=15)
            completed = errors = 0
            sequence = worker_index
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

    def worker(worker_index: int):
        nonlocal next_sequence
        if args.ramp_up_seconds > 0 and args.concurrency > 1:
            time.sleep(args.ramp_up_seconds * worker_index / (args.concurrency - 1))
        connection = http.client.HTTPConnection(args.host, args.port, timeout=15)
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
        results = list(pool.map(worker, range(args.concurrency)))
    duration = time.perf_counter() - started
    samples = [sample for worker_samples in results for sample in worker_samples]
    latencies = [sample[0] for sample in samples]
    errors = sum(1 for sample in samples if not sample[1])
    summary = {
        "generatedAt": dt.datetime.now(dt.timezone.utc).astimezone().isoformat(),
        "datasetRows": args.order_count,
        "parameters": {
            "requests": args.requests,
            "concurrency": args.concurrency,
            "warmupSeconds": args.warmup_seconds,
            "rampUpSeconds": args.ramp_up_seconds,
        },
        "results": {
            "throughputRps": round(args.requests / duration, 2),
            "averageMs": round(statistics.fmean(latencies), 2),
            "p95Ms": round(percentile(latencies, 95), 2),
            "p99Ms": round(percentile(latencies, 99), 2),
            "maxMs": round(max(latencies), 2),
            "errors": errors,
            "errorRatePercent": round(errors * 100 / args.requests, 3),
        },
    }
    script_dir = pathlib.Path(__file__).resolve().parent
    output_root = pathlib.Path(args.output_root) if args.output_root else script_dir / "results" / "sharding"
    run_dir = output_root / dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    run_dir.mkdir(parents=True, exist_ok=False)
    (run_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    result = summary["results"]
    (run_dir / "summary.md").write_text(
        f"""# HMDP sharding route benchmark

- Historical orders/router rows: {args.order_count}
- Requests / concurrency: {args.requests} / {args.concurrency}
- Scope: existing order-router lookup only; not a full-order query comparison

| QPS | Avg | P95 | P99 | Error rate |
|---:|---:|---:|---:|---:|
| {result['throughputRps']} | {result['averageMs']} ms | {result['p95Ms']} ms | {result['p99Ms']} ms | {result['errorRatePercent']}% |
""",
        encoding="utf-8",
    )
    print(
        f"Route lookup: {result['throughputRps']} req/s; avg={result['averageMs']} ms; "
        f"P95={result['p95Ms']} ms; P99={result['p99Ms']} ms; errors={result['errorRatePercent']}%",
        flush=True,
    )
    print(f"Summary: {run_dir / 'summary.md'}", flush=True)
    return 0 if errors == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
