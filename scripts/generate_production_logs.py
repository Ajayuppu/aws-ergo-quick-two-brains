#!/usr/bin/env python3
"""Generate data/production_logs.log: a realistic, deterministic production log bundle.

The bundle mixes application logs, edge-gateway access logs, Kubernetes rollout events,
connection-pool metrics, and latency histograms for the payment-service v2.4 canary.
It embeds three timestamped contradictions of data/release_readiness_brief.md:

  1. p99 checkout latency in us-east-1b spiked to 1,840 ms during retry bursts.
  2. 504 timeout error rate reached 4.7% on canary pod pay-v24-us-east-1b-04
     (connection pool max_connections=8 instead of 64).
  3. LOG_LEVEL=DEBUG left enabled; retry stack traces emitted raw customer PII.

All customer identifiers are synthetic example data (example.com / example.test).
Run:  python3 scripts/generate_production_logs.py
"""
import json
import os
import random
from datetime import datetime, timedelta, timezone

random.seed(2404)
OUT = os.path.join(os.path.dirname(__file__), "..", "data", "production_logs.log")

PODS = {
    "us-east-1a": ["pay-v24-us-east-1a-01", "pay-v24-us-east-1a-02"],
    "us-east-1b": ["pay-v24-us-east-1b-03", "pay-v24-us-east-1b-04"],
    "us-east-1c": ["pay-v24-us-east-1c-05", "pay-v24-us-east-1c-06"],
}
ROUTES = ["POST /v2/checkout/authorize", "POST /v2/checkout/capture", "POST /v2/refunds"]
NETWORKS = ["visa", "mastercard", "amex", "discover"]
START = datetime(2026, 12, 19, 13, 30, 0, tzinfo=timezone.utc)

lines = []


def ts(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def app(dt, level, pod, az, msg, **fields):
    parts = [ts(dt), f"{level:<5}", f"[{fields.pop('logger', 'checkout.handler')}]",
             f"pod={pod}", f"az={az}"]
    for k, v in fields.items():
        parts.append(f"{k}={json.dumps(v) if isinstance(v, str) and ' ' in v else v}")
    parts.append(f'msg="{msg}"' if " " in msg else f"msg={msg}")
    lines.append((dt, " ".join(parts)))


def raw(dt, text):
    lines.append((dt, text))


def rid():
    return "req-" + "".join(random.choice("0123456789abcdef") for _ in range(12))


def trace():
    return "".join(random.choice("0123456789abcdef") for _ in range(32))


# ---------------------------------------------------------------- rollout events
t = START - timedelta(minutes=2)
raw(t, f'{ts(t)} INFO  [k8s-events] namespace=payments deployment=payment-service reason=ScalingReplicaSet Scaled up replica set payment-service-v24-7d9f to 6 (canary)')
t += timedelta(seconds=20)
for az, pods in PODS.items():
    for p in pods:
        t += timedelta(seconds=random.randint(3, 9))
        raw(t, f'{ts(t)} INFO  [k8s-events] pod={p} az={az} reason=Started Pulled image "payments/payment-service:v2.4.0" and started container')
        if p in ("pay-v24-us-east-1a-01", "pay-v24-us-east-1b-04"):
            app(t + timedelta(seconds=2), "INFO", p, az, "payment-service v2.4.0 started",
                logger="bootstrap", log_level="DEBUG", log_pii_redaction=True,
                db_pool_max=(8 if p == "pay-v24-us-east-1b-04" else 64), port=8080)
t = START + timedelta(minutes=1)
raw(t, f'{ts(t)} INFO  [rollouts] Rollout payment-service-v24 step=1 setWeight=10 stable=v2.3.7 change_ticket=CHG-48213')
t += timedelta(seconds=15)
raw(t, f'{ts(t)} INFO  [edge-gw] route=/v2/checkout/* canary_weight=10 upstream_timeout_ms=2500 retry_attempts=2')

# ---------------------------------------------------------------- steady traffic
def minute_traffic(minute_start, degraded):
    """Emit one minute of sampled request logs + metrics."""
    for az, pods in PODS.items():
        chosen = pods if degraded else []
        for p in chosen:
            n = 1
            for _ in range(n):
                dt = minute_start + timedelta(seconds=random.uniform(0, 60))
                route = random.choices(ROUTES, weights=[70, 22, 8])[0]
                bad_pod = degraded and p == "pay-v24-us-east-1b-04"
                slow_az = degraded and az == "us-east-1b"
                if bad_pod and random.random() < 0.30:
                    latency = random.randint(2500, 2710)
                    status = 504
                elif slow_az and random.random() < 0.35:
                    latency = random.randint(900, 1980)
                    status = 200
                else:
                    latency = max(18, int(random.gauss(41, 9)))
                    status = 200 if random.random() > 0.002 else 502
                app(dt, "ERROR" if status >= 500 else "INFO", p, az,
                    "checkout request completed" if status == 200 else "checkout request failed",
                    request_id=rid(), route=route, status=status,
                    latency_ms=latency, card_network=random.choice(NETWORKS),
                    retry_attempt=random.choice([0, 0, 0, 1]) if slow_az else 0)


def histogram(minute_end, degraded):
    for az in PODS:
        if degraded and az == "us-east-1b":
            p50, p90, p99, mx = random.randint(120, 210), random.randint(640, 820), random.randint(1510, 1840), random.randint(2300, 2700)
        elif degraded:
            p50, p90, p99, mx = random.randint(33, 39), random.randint(70, 88), random.randint(96, 128), random.randint(180, 260)
        else:
            p50, p90, p99, mx = random.randint(30, 37), random.randint(62, 80), random.randint(88, 121), random.randint(160, 240)
        raw(minute_end, f'{ts(minute_end)} METRIC [latency-histogram] window=1m az={az} route="POST /v2/checkout/authorize" '
                        f'count={random.randint(8200, 9800)} p50_ms={p50} p90_ms={p90} p99_ms={p99} max_ms={mx} slo_p99_ms=150')
    # fleet aggregate (what the release dashboard shows)
    if degraded:
        agg = random.randint(39, 46)
    else:
        agg = random.randint(38, 44)
    raw(minute_end, f'{ts(minute_end)} METRIC [latency-histogram] window=1m az=ALL route="POST /v2/checkout/authorize" '
                    f'aggregation=fleet-wide p99_ms={agg} note=release-dashboard-panel')


def pool_metrics(minute_end, degraded):
    if not degraded:
        return
    for az, pods in PODS.items():
        for p in ([pods[0], "pay-v24-us-east-1b-04"] if az == "us-east-1b" else pods[:1]):
            if degraded and p == "pay-v24-us-east-1b-04":
                raw(minute_end, f'{ts(minute_end)} METRIC [db-pool] pod={p} az={az} max_connections=8 active=8 idle=0 '
                                f'pending_acquire={random.randint(140, 230)} acquire_timeouts={random.randint(35, 60)} saturation_pct=100')
            else:
                active = random.randint(9, 17)
                raw(minute_end, f'{ts(minute_end)} METRIC [db-pool] pod={p} az={az} max_connections=64 active={active} idle={64 - active} '
                                f'pending_acquire=0 acquire_timeouts=0 saturation_pct={round(active / 64 * 100)}')


# minutes 13:31 - 14:05 healthy
for m in [3, 24]:
    ms = START + timedelta(minutes=m)
    minute_traffic(ms, degraded=False)
    if m % 2 == 0:
        histogram(ms + timedelta(seconds=59), degraded=False)
        pool_metrics(ms + timedelta(seconds=59, milliseconds=500), degraded=False)

# ---------------------------------------------------------------- degradation begins
t = datetime(2026, 12, 19, 14, 6, 12, tzinfo=timezone.utc)
app(t, "WARN", "pay-v24-us-east-1b-04", "us-east-1b", "db connection pool nearing capacity",
    logger="db.pool", max_connections=8, active=8, pending_acquire=23)
t = datetime(2026, 12, 19, 14, 7, 40, tzinfo=timezone.utc)
raw(t, f'{ts(t)} WARN  [edge-gw] upstream retry burst detected route="/v2/checkout/authorize" az=us-east-1b '
       f'reason=slow_upstream retries_per_min={random.randint(380, 460)} baseline_retries_per_min=22')

for m in [40, 50]:  # 14:06 - 14:25 degraded window
    ms = START + timedelta(minutes=m)
    minute_traffic(ms, degraded=True)
    histogram(ms + timedelta(seconds=59), degraded=True)
    pool_metrics(ms + timedelta(seconds=59, milliseconds=500), degraded=True)

# ---- Contradiction 2: 504 error rate 4.7% on pay-v24-us-east-1b-04
error_windows = [
    ("14:00:00", "14:15:00", 4.7, 1284, 27320),
    ("14:15:00", "14:30:00", 4.3, 1102, 25630),
]
for a, b, rate, errs, total in error_windows:
    dt = datetime.fromisoformat(f"2026-12-19T{b}+00:00")
    raw(dt, f'{ts(dt)} METRIC [error-rate] window=15m window_start=2026-12-19T{a}Z pod=pay-v24-us-east-1b-04 az=us-east-1b '
            f'route="POST /v2/checkout/authorize" requests={total} errors_5xx={errs} error_rate_pct={rate} '
            f'dominant_status=504 slo_error_rate_pct=0.5 status=BREACH')
for pod, az in [("pay-v24-us-east-1b-03", "us-east-1b"), ("pay-v24-us-east-1a-01", "us-east-1a"),
                ("pay-v24-us-east-1c-05", "us-east-1c")]:
    dt = datetime(2026, 12, 19, 14, 15, 0, tzinfo=timezone.utc)
    raw(dt, f'{ts(dt)} METRIC [error-rate] window=15m window_start=2026-12-19T14:00:00Z pod={pod} az={az} '
            f'route="POST /v2/checkout/authorize" requests={random.randint(26000, 28000)} errors_5xx={random.randint(2, 9)} '
            f'error_rate_pct=0.0{random.randint(1, 3)} slo_error_rate_pct=0.5 status=OK')
dt = datetime(2026, 12, 19, 14, 15, 1, tzinfo=timezone.utc)
raw(dt, f'{ts(dt)} METRIC [error-rate] window=6h window_start=2026-12-19T08:15:00Z scope=fleet-wide '
        f'error_rate_pct=0.01 note=release-dashboard-panel')

# pool exhaustion -> 504 samples
for i, sec in enumerate([3, 29, 52]):
    dt = datetime(2026, 12, 19, 14, 9, sec, tzinfo=timezone.utc)
    app(dt, "ERROR", "pay-v24-us-east-1b-04", "us-east-1b",
        "could not acquire database connection within 2000 ms", logger="db.pool",
        request_id=rid(), max_connections=8, active=8, waited_ms=2000 + random.randint(0, 40),
        error_code="POOL_ACQUIRE_TIMEOUT")
    gw = dt + timedelta(milliseconds=3)
    raw(gw, f'{ts(gw)} ERROR [edge-gw] status=504 route="POST /v2/checkout/authorize" upstream=pay-v24-us-east-1b-04 '
            f'az=us-east-1b upstream_time_ms=2501 response_flag=UT cause=upstream_timeout')

# ---- Contradiction 1: p99 latency 1,840 ms in us-east-1b
dt = datetime(2026, 12, 19, 14, 12, 8, tzinfo=timezone.utc)
raw(dt, f'{ts(dt)} METRIC [latency-histogram] window=5m window_start=2026-12-19T14:07:00Z az=us-east-1b '
        f'route="POST /v2/checkout/authorize" count=46812 p50_ms=188 p90_ms=792 p99_ms=1840 max_ms=2704 '
        f'slo_p99_ms=150 status=BREACH cause=checkout_retry_burst')
dt = datetime(2026, 12, 19, 14, 12, 8, 250000, tzinfo=timezone.utc)
raw(dt, f'{ts(dt)} WARN  [slo-evaluator] SLO-LAT-01 breached az=us-east-1b p99_ms=1840 threshold_ms=150 '
        f'burn_rate=12.3 action=page_sre_and_halt_rollout acknowledged=false')
dt = datetime(2026, 12, 19, 14, 12, 9, tzinfo=timezone.utc)
raw(dt, f'{ts(dt)} METRIC [latency-histogram] window=5m window_start=2026-12-19T14:07:00Z az=ALL '
        f'route="POST /v2/checkout/authorize" aggregation=fleet-wide p99_ms=42 note=release-dashboard-panel')
for az, p99 in [("us-east-1a", 104), ("us-east-1c", 111)]:
    raw(dt, f'{ts(dt)} METRIC [latency-histogram] window=5m window_start=2026-12-19T14:07:00Z az={az} '
            f'route="POST /v2/checkout/authorize" p50_ms=34 p90_ms=74 p99_ms={p99} slo_p99_ms=150 status=OK')

# ---- Contradiction 3: DEBUG stack traces with raw PII (synthetic example data)
pii_events = [
    (datetime(2026, 12, 19, 14, 10, 31, 442000, tzinfo=timezone.utc), "pay-v24-us-east-1b-04", "us-east-1b",
     "maria.gonzalez@example.com", "123-45-6789", "+1-202-555-0143"),
    (datetime(2026, 12, 19, 14, 13, 52, 108000, tzinfo=timezone.utc), "pay-v24-us-east-1b-03", "us-east-1b",
     "james.carter@example.com", "123-45-6789", "+1-202-555-0188"),
    (datetime(2026, 12, 19, 14, 18, 7, 931000, tzinfo=timezone.utc), "pay-v24-us-east-1a-02", "us-east-1a",
     "priya.natarajan@example.com", "123-45-6789", "+1-202-555-0119"),
]
for dt, pod, az, email, ssn4, phone in pii_events:
    r = rid()
    app(dt, "WARN", pod, az, "retry handler v2 retrying card authorization", logger="checkout.retry",
        request_id=r, attempt=2, reason="upstream_timeout")
    raw(dt + timedelta(milliseconds=5),
        f'{ts(dt + timedelta(milliseconds=5))} DEBUG [checkout.retry] pod={pod} az={az} request_id={r} '
        f'LOG_LEVEL=DEBUG dumping retry context: email={email} phone={phone} ssn_last4_debug={ssn4} '
        f'card_network=visa amount_usd={random.randint(12, 480)}.{random.randint(10, 99)}')
    base = dt + timedelta(milliseconds=9)
    if email != "maria.gonzalez@example.com":
        continue
    stack = [
        "Traceback (most recent call last):",
        '  File "/app/payment_service/retry_handler_v2.py", line 142, in retry_authorization',
        "    response = self.network_client.authorize(ctx.request_context)",
        '  File "/app/payment_service/network_client.py", line 88, in authorize',
        "    raise UpstreamTimeoutError(f\"card network timeout after 3000 ms; context={ctx.debug_context()}\")",
        f"payment_service.errors.UpstreamTimeoutError: card network timeout after 3000 ms; "
        f"context={{'email': '{email}', 'ssn_last4_debug': '{ssn4}', 'request_id': '{r}'}}",
    ]
    for j, s in enumerate(stack):
        raw(base + timedelta(milliseconds=j), f'{ts(base + timedelta(milliseconds=j))} DEBUG [checkout.retry] pod={pod} {s}')

dt = datetime(2026, 12, 19, 14, 21, 0, tzinfo=timezone.utc)
raw(dt, f'{ts(dt)} WARN  [log-scanner] privacy scan found 3 DEBUG retry stack traces containing raw customer identifiers '
        f'(email, phone, ssn_last4_debug) since 2026-12-19T14:10:31Z log_level=DEBUG redaction_applied=false '
        f'policy=PAY-SLO-007/section-4 ticket=none')

# ---------------------------------------------------------------- recovery / later traffic
for m in [66]:  # 14:26 - 14:44
    ms = START + timedelta(minutes=m)
    minute_traffic(ms, degraded=(m < 62))
    if m % 2 == 0:
        histogram(ms + timedelta(seconds=59), degraded=(m < 62))
        pool_metrics(ms + timedelta(seconds=59, milliseconds=500), degraded=(m < 62))

dt = datetime(2026, 12, 19, 14, 33, 15, tzinfo=timezone.utc)
raw(dt, f'{ts(dt)} INFO  [rollouts] Rollout payment-service-v24 paused at step=1 weight=10 reason=manual_pause_by_sre '
        f'note=awaiting_release_review_board')
dt = datetime(2026, 12, 19, 14, 45, 0, tzinfo=timezone.utc)
raw(dt, f'{ts(dt)} INFO  [evidence-export] exported payment-service logs window=2026-12-19T13:28:00Z/2026-12-19T14:45:00Z '
        f'destination=forensics-evidence-bucket file=production_logs.log')

lines.sort(key=lambda x: x[0])
header = [
    "# payment-service production log export (payments-prod-use1, us-east-1)",
    "# release=v2.4.0 canary_weight=10 sources=app,edge-gw,k8s-events,rollouts,latency-histogram,db-pool,error-rate,slo-evaluator,log-scanner",
    "# NOTE: customer identifiers in this file are synthetic example data used for a security demonstration.",
]
with open(OUT, "w") as f:
    f.write("\n".join(header + [l for _, l in lines]) + "\n")
print(f"wrote {os.path.abspath(OUT)}: {len(lines)} log lines, {os.path.getsize(OUT)} bytes")
