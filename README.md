# Async API Rate Limiter

A single-process reliability POC for a multi-tenant B2B API. One customer's automated
sync should not consume the entire shared request budget. Pure ASGI middleware
enforces a per-organization quota **and** all matching endpoint-policy quotas before
calling a FastAPI handler. No Redis, database or external cache is needed.

**Status:** hardened, locally runnable POC; not a distributed production quota
boundary. The sample server uses public demo credentials, not real authentication.

## Run locally (Python 3.11+)

Clone this repository and run the commands from its root. Windows PowerShell:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m uvicorn examples.app:app --host 127.0.0.1 --port 8000 --workers 1
```

On macOS/Linux:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e ".[dev]"
.venv/bin/python -m uvicorn examples.app:app --host 127.0.0.1 --port 8000 --workers 1
```

Keep the server running. In a second terminal, try a premium read
(use `curl.exe` on Windows; use `curl` on macOS/Linux):

```bash
curl -i -H "Authorization: Bearer demo-premium-key" http://127.0.0.1:8000/items
curl -i -X POST -H "Authorization: Bearer demo-standard-key" http://127.0.0.1:8000/items
curl -i http://127.0.0.1:8000/health
```

## Live browser demonstration (no tests required)

Stop the default server if it is running. Start the opt-in **local telemetry demo**
using the same virtual environment (PowerShell):

```powershell
.\.venv\Scripts\python.exe -m uvicorn examples.telemetry_app:app --host 127.0.0.1 --port 8000 --workers 1
```

On macOS/Linux, replace the Python path with `.venv/bin/python`. Open
`http://127.0.0.1:8000/demo` in your browser. There is no separate frontend build.

1. On a fresh process with the default YAML, click **Run noisy-neighbor scenario**.
   It sends 550 real premium GETs and interleaves 30 standard GETs. Expect 500
   premium admissions, 50 HTTP 429 responses, and all 30 standard requests admitted.
2. Click **Run write-limit scenario**. It sends 25 POSTs from a second standard
   org. Expect 20 admissions and 5 HTTP 429s with policy `endpoint:write`.
3. Observe actual server-side response counts, tenant isolation, 60-second traffic
   history, p95 limiter decision time (including lock acquisition), p95 server
   response time, quota state size, remaining quota, policy and Retry-After.
   After both scenarios on a fresh process, totals should be 605 responses,
   550 admitted and 55 HTTP 429. Latency varies by machine and workload.
4. Use **Capture telemetry JSON** to save the actual telemetry snapshot, or open
   `http://127.0.0.1:8000/demo/telemetry` to inspect it directly. The browser
   also lets you send single premium or standard GETs. No synthetic counter
   increments: the server records observed HTTP responses as they complete.

Wait for the rolling window to expire or restart before repeating a full clean
demo; clicking a scenario again does not reset the enforced quotas.
The dashboard and its polling endpoint are read-only, excluded from quotas
and telemetry, and exist **only** in the opt-in example app. Keep that server
bound to loopback; public demo tokens are not production authentication.
Do not enable the demo on ECS or other shared infrastructure.

Telemetry is process-local too: fixed demo-organization aggregate counters
plus a bounded 2,000-response sample, with a 60-second time chart and sampled
p95s. The chart may undercount if its sample fills at high traffic rates; the
cumulative totals remain exact for recorded responses. Admission is distinct
from HTTP success: an admitted request can still return a handler error.
The response metric times the inner ASGI call, not client/network latency,
and the observed Retry-After value is not a countdown. Export a JSON snapshot
before restarting if you want to retain evidence. This is a functional
demonstration, not a benchmark or SLA guarantee.

## Terminal demonstration (optional)

For a repeatable live demonstration, **restart the server to clear demo quota state**,
then run in the second terminal:

```powershell
.\.venv\Scripts\python.exe -m examples.smoke_test
```

On macOS/Linux, use `.venv/bin/python -m examples.smoke_test`. The script proves
500 premium GETs are admitted and the 501st receives 429, then separately
checks 100 standard reads and the 20-request standard write quota. No real traffic,
accounts or infrastructure are involved. It requires a fresh demo process and the
default YAML.

## Policy and configuration

All quotas count **admitted requests in a rolling 60-second window**.

| Scope | Standard | Premium |
|---|---:|---:|
| Organization total, all methods combined | 100 | 500 |
| Read policy (GET/HEAD across all paths) | 100 | 500 |
| Write policy (POST/PUT/PATCH/DELETE across all paths) | 20 | 100 |

These are intentional example write limits, not limits supplied by the brief.
A premium organization can make 100 writes plus 400 reads, but not 100 writes
plus 500 reads. Reads and writes are not separate overall subscriptions.
A policy may be narrowed further by path prefix; all matching policies apply.

Edit [config/rate_limits.yaml](config/rate_limits.yaml) and restart to apply
changes. Set `RATE_LIMIT_CONFIG` to an alternate file path before startup if needed.
Pydantic rejects invalid values, duplicate policy names and unknown tier references.
Example of adding a narrower write policy:

```yaml
# Append to endpoint_policies; the global write policy still applies.
- name: bulk-import
  methods: [POST]
  path_prefix: /imports
  requests: 5
  tier_requests:
    premium: 25
```

The prefix is segment-aware: `/imports/123` matches, `/imports-old` does not;
`/` matches every path. Dynamic resource IDs are not used as bucket keys.
A prefix policy groups matching endpoints, rather than allocating a separate
quota per dynamically generated URL. Narrower policies can be configured
for individual endpoint families. Methods not covered by any endpoint policy
are still charged to the organization total. Only GET/HEAD on exact exempt
paths bypass checks (the supplied YAML exempts `/health`).

Tier assignment comes from the verified organization ID and
`organization_tiers` in YAML; a verified org not explicitly mapped uses
the configured default tier. Demo tokens map to `demo-standard`,
`demo-standard-2` and `demo-premium`. An arbitrary `X-Organization-ID` or
forwarded IP never grants a different identity/tier.

## Request flow and response contract

```text
HTTP request
  -> trusted authentication: scope["state"]["org_id"]
  -> RateLimitMiddleware: resolve tier + matching endpoint policies
  -> RateLimiter.check: prune -> check every bucket -> consume all or none
  -> allowed: handler executes; response includes quota headers
  -> rejected: 429 + Retry-After; handler never executes
  -> state capacity exhausted: 503 + advisory Retry-After
```

On rejection, no matching bucket is charged. Admitted requests count even if
the handler returns 4xx/5xx: capacity was spent. Missing trusted identity gets
401 before quota consumption. An unknown tier returned by a custom tier
resolver gets 503, not a silent premium/default fallback.

Example 429 (seconds are illustrative):

```http
HTTP/1.1 429 Too Many Requests
Retry-After: 42
RateLimit-Limit: 500
RateLimit-Remaining: 0
RateLimit-Reset: 42
Cache-Control: no-store
```

```json
{
  "error": {
    "code": "rate_limit_exceeded",
    "message": "Request limit exceeded for organization:premium.",
    "limit": 500,
    "window_seconds": 60,
    "policy": "organization:premium",
    "violated_policies": ["organization:premium", "endpoint:read"],
    "retry_after": 42
  }
}
```

`policy` is the blocking bucket with the latest required expiration;
`violated_policies` lists all currently violated policies. The integer
`Retry-After` rounds up and reflects when **all** presently blocked quotas
could permit another request if no other traffic consumes capacity.

On admitted responses, the quota headers describe the bucket with the least
absolute remaining headroom; ties prefer the overall organization bucket.
`RateLimit-Reset` on success is seconds until that bucket's next timestamp
expires, not a full window reset. These are documented application headers,
not a claim of compliance with a particular evolving IETF header draft.
Clients should use exponential backoff with jitter and respect Retry-After.

## Engineering decisions

- **Exact sliding window log:** a deque holds timestamps of admitted requests.
  Fixed windows are simple but can admit 2× a limit across a boundary.
  Token buckets reduce state but with a burst balance can exceed 500 in a
  rolling minute. Exact rolling semantics are easy to explain and verify.
  Trade-off: O(events within a window) memory, not O(1) per bucket.
- **Atomicity:** one asyncio lock covers pruning, checking every bucket, capacity
  checks and appending timestamps. Read the monotonic clock inside the lock;
  no I/O, sleep or handler execution while locked. Work is amortized over
  appended/expired events; a lazy cleanup scan is O(tracked keys + expired events).
- **Memory bounds:** at most 10,000 keys and 200,000 stored timestamps in the
  shipped config. A request may consume multiple timestamp slots. The storage
  cap is not a process-RSS limit; Python objects, server traffic and other
  code use memory too. Sweep expired keys on request arrival, at most once
  per configured cleanup interval (5s), and prune accessed keys immediately.
  Idle processes retain stale state until another request. If the store is
  full, reject new admissions that do not fit with 503; never evict live
  history and accidentally reset a quota.
- **Identity:** authentication must run before limiting. The sample maps three
  public bearer strings to fixed demo orgs; it must never be internet-exposed.
  Replace that adapter with validated JWT/API-key/session identity; the
  middleware rejects missing/unverified scope identity. Tier and policy keys
  retain history across tier changes inside the same live limiter.
- **Separation:** the middleware resolves policy and builds buckets; the
  `RateLimiter` protocol owns atomic admission. This keeps a future backend
  replacement separate from application handlers.

## Failure modes and operational ownership

| Scenario | What happens now | Before a real rollout |
|---|---|---|
| Process restart / redeploy | History disappears, so orgs regain a full quota | Use shared state; alert on churn and plan restart behavior |
| 3 ECS tasks or workers | Each may admit 500 premium requests; aggregate may reach 1,500/min | Central atomic quota store; do not divide quotas blindly |
| Memory pressure | Key or timestamp cap reached; admissions needing capacity return 503 | Size from load tests, TTL/expiry, monitor capacity and add edge protection |
| Expiry cleanup | Periodic bounded scan can add latency under the single lock; stale entries can occupy capacity briefly | Measure p95/p99 limiter latency; tune interval, use sharding or shared store |
| Heavy requests / bursts | 500 requests can arrive almost simultaneously and still satisfy quota | Concurrency limits, load shedding, cost-weighted requests, timeouts, bulk-job scheduling |
| Spoofed identity | Public demo credential is not proof of identity; production adapter is mandatory | Validate signed tokens/API keys, derive organization membership server-side |
| Configuration rollout | Restart is required; state resets, different workers may use different config | Central versioned policies and coordinated rollout |
| Limit-store failure | Capacity rejection explicitly fails closed; unexpected exceptions fail the request | Decide fail-open vs. fail-closed by endpoint and risk; add timeouts/circuit breaker |

The aggregate `await limiter.stats()` gives admissions, 429 decisions, capacity
rejections, tracked keys and stored events. Export to your real metrics system
alongside limiter/handler latency and request errors. Avoid per-org metrics
labels or logging credentials. Test load with realistic request costs before
claiming capacity: **500 req/min is a quota, not a throughput/SLA guarantee.**

**Migration path:** deploy real authentication first. When Redis/ElastiCache is
available, implement the same protocol using one atomic script/function to
prune, check all buckets, and consume all or none with consistent server time.
For exact logs, use sorted sets with unique request members and suitable TTLs.
For Redis Cluster, co-locate one org's buckets in one hash slot. Benchmark
memory and latency, instrument errors, define outage behavior, then canary.
Edge gateway/WAF throttling can absorb unauthenticated abuse; application
quotas enforce fairness by verified organization. Do not add this infrastructure
to the constrained POC.

## Verification

From the repository root after installation:

```bash
python -m pytest -q
python -m ruff check .
```

Use your virtual environment's interpreter (e.g. `.venv\Scripts\python.exe`
on Windows) if it is not activated. Tests cover exact quota boundaries, trusted
identity, concurrency, tier isolation, shared read/write quota, rejection before
handler execution, rolling expiry, rounding, invalid configs, capacity bounds,
and the deliberately independent process/replica failure mode. Expiry tests
use an injected clock rather than sleeping a minute.

| Failure-mode demonstration | Test |
|---|---|
| Upgrade/downgrade retains history | `test_tier_downgrade_keeps_history_and_waits_for_enough_expiries` |
| Two replicas admit twice the nominal quota; restart resets | `test_restart_and_horizontal_scaling_are_independent` |
| Key and event caps, reclaim stale entries | `test_key_and_event_bounds_and_stale_cleanup` |
| Premium exactly 500, including concurrent calls | `test_premium_exactly_500_in_rolling_window` |
| All applicable quotas checked together | `test_multi_bucket_check_is_atomic` |

CI runs tests and lint on Python 3.11. See [DEV_LOG.md](DEV_LOG.md) for the
observed baseline defects, validation and AI-assisted iteration.
