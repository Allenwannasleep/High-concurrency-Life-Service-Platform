#!/usr/bin/env python3
"""End-to-end Redis + Lua + Kafka seckill benchmark using only the Python standard library."""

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


def request_json(base_url: str, path: str, *, method="GET", body=None, headers=None, timeout=20):
    data = None if body is None else json.dumps(body).encode("utf-8")
    merged_headers = {"Accept": "application/json"}
    if data is not None:
        merged_headers["Content-Type"] = "application/json"
    if headers:
        merged_headers.update(headers)
    request = urllib.request.Request(
        urllib.parse.urljoin(base_url.rstrip("/") + "/", path.lstrip("/")),
        data=data,
        headers=merged_headers,
        method=method,
    )
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
            return response.status, payload, (time.perf_counter() - started) * 1000
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            payload = {"success": False, "errorMsg": raw}
        return exc.code, payload, (time.perf_counter() - started) * 1000


def percentile(values: list[float], p: float) -> float:
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, math.ceil(len(ordered) * p / 100) - 1))
    return ordered[index]


def latency_stats(values: list[float]) -> dict:
    return {
        "averageMs": round(statistics.fmean(values), 2),
        "p50Ms": round(percentile(values, 50), 2),
        "p95Ms": round(percentile(values, 95), 2),
        "p99Ms": round(percentile(values, 99), 2),
        "maxMs": round(max(values), 2),
    }


def login(base_url: str, phone: str, client_ip: str) -> dict:
    query = urllib.parse.urlencode({"phone": phone})
    status, code_payload, _ = request_json(
        base_url,
        f"/user/code?{query}",
        method="POST",
        headers={"X-Forwarded-For": client_ip},
    )
    if status != 200 or not code_payload.get("success"):
        raise RuntimeError(f"send code failed for {phone}: {code_payload}")
    status, login_payload, _ = request_json(
        base_url,
        "/user/login",
        method="POST",
        body={"phone": phone, "code": str(code_payload.get("data"))},
        headers={"X-Forwarded-For": client_ip},
    )
    if status != 200 or not login_payload.get("success") or not login_payload.get("data"):
        raise RuntimeError(f"login failed for {phone}: {login_payload}")
    return {"phone": phone, "token": str(login_payload["data"]), "clientIp": client_ip}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8085")
    parser.add_argument("--stock", type=int, default=50)
    parser.add_argument("--users", type=int, default=100)
    parser.add_argument("--concurrency", type=int, default=50)
    parser.add_argument("--persistence-timeout", type=float, default=30.0)
    parser.add_argument("--redis-cli", default=r"C:\software\redis\redis-cli.exe")
    parser.add_argument("--redis-prefix", default="hmdp-")
    parser.add_argument("--output-root", default="")
    args = parser.parse_args()
    if args.stock < 2 or args.users < 1 or args.concurrency < 1:
        parser.error("stock must be at least 2; users and concurrency must be positive")
    if args.users <= args.stock:
        parser.error("users must be greater than stock so oversell protection is exercised")

    script_dir = pathlib.Path(__file__).resolve().parent
    output_root = pathlib.Path(args.output_root) if args.output_root else script_dir / "results" / "seckill"
    run_dir = output_root / dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    run_dir.mkdir(parents=True, exist_ok=False)

    now = dt.datetime.now()
    voucher_payload = {
        "shopId": 1,
        "title": f"BENCHMARK-{now:%Y%m%d-%H%M%S}",
        "subTitle": "automated seckill benchmark",
        "rules": "benchmark only",
        "payValue": 100,
        "actualValue": 50,
        "type": 1,
        "status": 1,
        "stock": args.stock,
        "beginTime": (now - dt.timedelta(minutes=1)).strftime("%Y-%m-%d %H:%M:%S"),
        "endTime": (now + dt.timedelta(minutes=30)).strftime("%Y-%m-%d %H:%M:%S"),
    }
    status, voucher_result, _ = request_json(
        args.base_url, "/voucher/seckill", method="POST", body=voucher_payload
    )
    if status != 200 or not voucher_result.get("success") or not voucher_result.get("data"):
        raise RuntimeError(f"test voucher creation failed: {voucher_result}")
    voucher_id = str(voucher_result["data"])
    print(f"Created benchmark voucher {voucher_id} with stock {args.stock}", flush=True)

    phone_seed = int(time.time() * 1000) % 100_000_000
    user_specs = [
        (
            f"138{(phone_seed + index) % 100_000_000:08d}",
            f"10.77.{index // 250}.{index % 250 + 1}",
        )
        for index in range(args.users)
    ]
    print(f"Preparing {args.users} users and one-time access tokens ...", flush=True)
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(20, args.concurrency)) as pool:
        users = list(pool.map(lambda item: login(args.base_url, item[0], item[1]), user_specs))

    def issue_access_token(user: dict) -> str:
        status_code, payload, _ = request_json(
            args.base_url,
            f"/voucher-order/seckill/token/{voucher_id}",
            headers={
                "authorization": user["token"],
                "X-Forwarded-For": user["clientIp"],
            },
        )
        if status_code != 200 or not payload.get("success") or not payload.get("data"):
            raise RuntimeError(f"access-token issue failed: {payload}")
        return str(payload["data"])

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(20, args.concurrency)) as pool:
        access_tokens = list(pool.map(issue_access_token, users))
    for user, access_token in zip(users, access_tokens):
        user["accessToken"] = access_token

    start_gate = threading.Event()

    def submit_order(index_and_user, wait_for_gate=True):
        index, user = index_and_user
        if wait_for_gate:
            start_gate.wait()
        query = urllib.parse.urlencode({"accessToken": user["accessToken"]})
        status_code, payload, elapsed = request_json(
            args.base_url,
            f"/voucher-order/seckill/{voucher_id}?{query}",
            method="POST",
            headers={
                "authorization": user["token"],
                "X-Forwarded-For": user["clientIp"],
            },
        )
        return {
            "index": index,
            "status": status_code,
            "payload": payload,
            "elapsedMs": elapsed,
            "completedAt": time.perf_counter(),
        }

    preflight = submit_order((0, users[0]), wait_for_gate=False)
    if not (
        preflight["status"] == 200
        and preflight["payload"].get("success") is True
        and preflight["payload"].get("data") is not None
    ):
        raise RuntimeError(f"preflight order was not accepted: {preflight['payload']}")

    duplicate_ip = "172.31.255.1"
    status_code, token_payload, _ = request_json(
        args.base_url,
        f"/voucher-order/seckill/token/{voucher_id}",
        headers={"authorization": users[0]["token"], "X-Forwarded-For": duplicate_ip},
    )
    duplicate_payload = None
    if status_code == 200 and token_payload.get("success") and token_payload.get("data"):
        duplicate_query = urllib.parse.urlencode({"accessToken": str(token_payload["data"])})
        _, duplicate_payload, _ = request_json(
            args.base_url,
            f"/voucher-order/seckill/{voucher_id}?{duplicate_query}",
            method="POST",
            headers={"authorization": users[0]["token"], "X-Forwarded-For": duplicate_ip},
        )
    duplicate_message = str((duplicate_payload or {}).get("errorMsg", ""))
    duplicate_prevented = (
        duplicate_payload is not None
        and duplicate_payload.get("success") is not True
        and "已领取" in duplicate_message
    )

    concurrent_users = list(enumerate(users[1:], start=1))
    print(
        f"Submitting {len(concurrent_users)} concurrent orders after one accepted preflight order ...",
        flush=True,
    )
    load_started = time.perf_counter()
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        futures = [pool.submit(submit_order, pair) for pair in concurrent_users]
        start_gate.set()
        concurrent_samples = [future.result() for future in futures]
    load_finished = time.perf_counter()
    order_samples = [preflight, *concurrent_samples]
    accepted = [
        sample
        for sample in order_samples
        if sample["status"] == 200
        and sample["payload"].get("success") is True
        and sample["payload"].get("data") is not None
    ]
    for sample in accepted:
        sample["orderId"] = str(sample["payload"]["data"])

    pending = {sample["orderId"]: sample for sample in accepted}
    persistence_lags = []
    persistence_deadline = time.perf_counter() + args.persistence_timeout

    def persisted(sample: dict) -> bool:
        user = users[sample["index"]]
        status_code, payload, _ = request_json(
            args.base_url,
            "/voucher-order/get/seckill/voucher/order-id",
            method="POST",
            body={"orderId": sample["orderId"]},
            headers={"authorization": user["token"]},
        )
        return status_code == 200 and payload.get("success") is True and str(payload.get("data")) == sample["orderId"]

    while pending and time.perf_counter() < persistence_deadline:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(20, len(pending))) as pool:
            checks = list(pool.map(persisted, list(pending.values())))
        detected_at = time.perf_counter()
        for sample, is_persisted in zip(list(pending.values()), checks):
            if is_persisted:
                persistence_lags.append((detected_at - sample["completedAt"]) * 1000)
                pending.pop(sample["orderId"], None)
        if pending:
            time.sleep(0.05)
    persistence_finished = time.perf_counter()

    def redis_value(*command: str) -> str:
        completed = subprocess.run(
            [args.redis_cli, *command], check=True, capture_output=True, text=True
        )
        return completed.stdout.strip()

    remaining_stock = int(
        redis_value("GET", f"{args.redis_prefix}seckill:stock:{{{voucher_id}}}")
    )
    redis_reserved_users = int(
        redis_value("SCARD", f"{args.redis_prefix}seckill:user:{{{voucher_id}}}")
    )
    latencies = [sample["elapsedMs"] for sample in order_samples]
    unique_order_ids = len({sample["orderId"] for sample in accepted})
    load_duration = load_finished - load_started
    summary = {
        "generatedAt": dt.datetime.now(dt.timezone.utc).astimezone().isoformat(),
        "target": args.base_url,
        "voucherId": voucher_id,
        "parameters": {
            "initialStock": args.stock,
            "users": args.users,
            "concurrency": args.concurrency,
        },
        "requestResults": {
            **latency_stats(latencies),
            "throughputRps": round(len(concurrent_users) / load_duration, 2),
            "concurrentPhaseRequests": len(concurrent_users),
            "preflightAccepted": 1,
            "accepted": len(accepted),
            "rejected": args.users - len(accepted),
            "uniqueAcceptedOrderIds": unique_order_ids,
        },
        "reliability": {
            "oversold": len(accepted) > args.stock,
            "acceptedEqualsStock": len(accepted) == args.stock,
            "duplicateOrderPrevented": duplicate_prevented,
            "duplicateResponse": duplicate_payload,
            "remainingStock": remaining_stock,
            "redisReservedUsers": redis_reserved_users,
        },
        "asynchronousPersistence": {
            "confirmed": len(accepted) - len(pending),
            "timedOut": len(pending),
            "drainAfterLastResponseMs": round((persistence_finished - load_finished) * 1000, 2),
            "averageLagMs": round(statistics.fmean(persistence_lags), 2) if persistence_lags else None,
            "p95LagMs": round(percentile(persistence_lags, 95), 2) if persistence_lags else None,
            "maxLagMs": round(max(persistence_lags), 2) if persistence_lags else None,
        },
        "rejectedExamples": [sample["payload"] for sample in order_samples if sample not in accepted][:10],
    }
    (run_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    request_results = summary["requestResults"]
    async_results = summary["asynchronousPersistence"]
    reliability = summary["reliability"]
    markdown = f"""# HMDP seckill benchmark

- Voucher: {voucher_id}
- Initial stock: {args.stock}
- Users: {args.users}
- Concurrency: {args.concurrency}

| Metric | Value |
|---|---:|
| Request throughput | {request_results['throughputRps']} req/s |
| Average / P95 / P99 | {request_results['averageMs']} / {request_results['p95Ms']} / {request_results['p99Ms']} ms |
| Accepted / rejected | {request_results['accepted']} / {request_results['rejected']} |
| Unique accepted order IDs | {request_results['uniqueAcceptedOrderIds']} |
| Oversold | {reliability['oversold']} |
| Accepted equals stock | {reliability['acceptedEqualsStock']} |
| Duplicate order prevented | {reliability['duplicateOrderPrevented']} |
| Redis remaining stock / reserved users | {reliability['remainingStock']} / {reliability['redisReservedUsers']} |
| Orders asynchronously persisted | {async_results['confirmed']} / {request_results['accepted']} |
| Persistence lag P95 | {async_results['p95LagMs']} ms |
| Queue drain after last response | {async_results['drainAfterLastResponseMs']} ms |

The setup phase creates a dedicated voucher and one authenticated user per contender. Unique `X-Forwarded-For` values simulate independent clients so the application's IP rate limiter does not intentionally reject the load before the Redis/Lua path. Request throughput excludes user and voucher setup. The benchmark leaves its clearly titled test voucher and users in the local test databases for auditability.
"""
    (run_dir / "summary.md").write_text(markdown, encoding="utf-8")
    print(
        f"Throughput: {request_results['throughputRps']} req/s; P95: {request_results['p95Ms']} ms; "
        f"accepted/rejected: {len(accepted)}/{args.users - len(accepted)}",
        flush=True,
    )
    print(
        f"Oversold={reliability['oversold']}; duplicatePrevented={duplicate_prevented}; "
        f"persisted={async_results['confirmed']}/{len(accepted)}; persistenceP95={async_results['p95LagMs']} ms",
        flush=True,
    )
    print(f"Summary: {run_dir / 'summary.md'}", flush=True)
    success = (
        len(accepted) == args.stock
        and unique_order_ids == len(accepted)
        and not reliability["oversold"]
        and duplicate_prevented
        and remaining_stock == 0
        and redis_reserved_users == args.stock
        and not pending
    )
    return 0 if success else 2


if __name__ == "__main__":
    raise SystemExit(main())
