#!/usr/bin/env python3
"""Warm an HTTP endpoint with persistent per-worker connections; samples are discarded."""

from __future__ import annotations

import argparse
import concurrent.futures
import http.client
import json
import threading
import time
import urllib.parse


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", required=True)
    parser.add_argument("--seconds", type=float, default=30)
    parser.add_argument("--concurrency", type=int, default=50)
    args = parser.parse_args()
    if args.seconds <= 0 or args.concurrency <= 0:
        parser.error("seconds and concurrency must be positive")

    target = urllib.parse.urlsplit(args.url)
    if target.scheme not in {"http", "https"} or not target.hostname:
        parser.error("url must be an absolute HTTP(S) URL")
    connection_type = (
        http.client.HTTPSConnection if target.scheme == "https" else http.client.HTTPConnection
    )
    path = urllib.parse.urlunsplit(("", "", target.path or "/", target.query, ""))
    deadline = time.perf_counter() + args.seconds
    totals = {"requests": 0, "errors": 0}
    totals_lock = threading.Lock()

    def worker() -> None:
        requests = 0
        errors = 0
        connection = connection_type(target.hostname, target.port, timeout=10)
        try:
            while time.perf_counter() < deadline:
                try:
                    connection.request("GET", path, headers={"Accept": "application/json"})
                    response = connection.getresponse()
                    payload = json.loads(response.read().decode("utf-8"))
                    requests += 1
                    if response.status != 200 or payload.get("success") is not True:
                        errors += 1
                except (OSError, http.client.HTTPException, json.JSONDecodeError):
                    errors += 1
                    connection.close()
                    connection = connection_type(target.hostname, target.port, timeout=10)
        finally:
            connection.close()
            with totals_lock:
                totals["requests"] += requests
                totals["errors"] += errors

    started = time.perf_counter()
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        list(pool.map(lambda _: worker(), range(args.concurrency)))
    elapsed = time.perf_counter() - started
    print(
        f"Warm-up: {totals['requests']} requests in {elapsed:.2f}s; "
        f"errors={totals['errors']} (samples discarded)",
        flush=True,
    )
    return 0 if totals["errors"] == 0 else 2


if __name__ == "__main__":
    raise SystemExit(main())
