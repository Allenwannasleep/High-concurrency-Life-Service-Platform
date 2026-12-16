#!/usr/bin/env python3
"""Exercise shop cache penetration or hot-key rebuild with bounded persistent connections."""

from __future__ import annotations

import argparse
import concurrent.futures
import http.client
import json
import math
import statistics
import threading
import time


def percentile(values: list[float], p: float) -> float:
    values = sorted(values)
    return values[max(0, min(len(values) - 1, math.ceil(len(values) * p / 100) - 1))]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8085)
    parser.add_argument("--requests", type=int, default=1000)
    parser.add_argument("--concurrency", type=int, default=100)
    parser.add_argument("--first-id", type=int, default=9_000_000_000)
    parser.add_argument("--distinct-ids", action="store_true")
    parser.add_argument("--expect-success", action="store_true")
    args = parser.parse_args()

    next_sequence = 0
    sequence_lock = threading.Lock()
    start_gate = threading.Event()

    def worker():
        nonlocal next_sequence
        connection = http.client.HTTPConnection(args.host, args.port, timeout=15)
        samples = []
        start_gate.wait()
        while True:
            with sequence_lock:
                if next_sequence >= args.requests:
                    break
                sequence = next_sequence
                next_sequence += 1
            shop_id = args.first_id + sequence if args.distinct_ids else args.first_id
            started = time.perf_counter()
            valid = False
            try:
                connection.request("GET", f"/shop/{shop_id}", headers={"Accept": "application/json"})
                response = connection.getresponse()
                payload = json.loads(response.read().decode("utf-8"))
                business_success = payload.get("success") is True
                valid = response.status == 200 and business_success == args.expect_success
            except (OSError, http.client.HTTPException, json.JSONDecodeError):
                connection.close()
                connection = http.client.HTTPConnection(args.host, args.port, timeout=15)
            samples.append(((time.perf_counter() - started) * 1000, valid))
        connection.close()
        return samples

    started = time.perf_counter()
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        futures = [pool.submit(worker) for _ in range(args.concurrency)]
        start_gate.set()
        samples = [sample for future in futures for sample in future.result()]
    duration = time.perf_counter() - started
    latencies = [sample[0] for sample in samples]
    errors = sum(1 for sample in samples if not sample[1])
    print(
        json.dumps(
            {
                "requests": args.requests,
                "concurrency": args.concurrency,
                "distinctIds": args.distinct_ids,
                "throughputRps": round(args.requests / duration, 2),
                "averageMs": round(statistics.fmean(latencies), 2),
                "p95Ms": round(percentile(latencies, 95), 2),
                "p99Ms": round(percentile(latencies, 99), 2),
                "errors": errors,
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    return 0 if errors == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
