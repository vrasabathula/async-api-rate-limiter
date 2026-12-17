# Async API Rate Limiter

Async-safe, in-memory ASGI middleware enforcing organization and endpoint request
limits before application handlers run. Built for FastAPI/Starlette, with a
framework-independent decision engine.

## Quick start

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
uvicorn examples.app:app --reload
pytest -q
```

Try `GET /items`, then `POST /items` repeatedly. The demo uses
`X-Organization-ID` for convenience only. **Never trust this header in production.**
Authentication middleware must set `scope["state"]["org_id"]` from a verified
JWT/API key/session.

## Policy configuration

Edit `config/rate_limits.yaml` and restart/redeploy the process to apply changes:

```yaml
window_seconds: 60
default_tier: standard
tiers:
  standard: {requests: 100}
  premium: {requests: 500}
endpoint_policies:
  - name: write
    methods: [POST, PUT, PATCH, DELETE]
    path_prefix: /items
    requests: 20
  - name: read
    methods: [GET]
    path_prefix: /items
    requests: 100
max_tracked_keys: 10000
```

Every request must pass its organization tier bucket and all matching endpoint
buckets. The checks and increments are atomic within this process: a rejected
write does not consume the organization bucket.

## Response contract

HTTP 429 includes JSON identifying the policy and limit, plus `Retry-After`,
`RateLimit-Limit`, `RateLimit-Remaining`, and `RateLimit-Reset` headers.
When memory capacity is exhausted, new keys receive 503 rather than a misleading
429; existing keys continue to work.

## Design

- Sliding window with monotonic timestamps.
- One `asyncio.Lock` protects check-and-consume across all applicable buckets.
- Organization identity comes from trusted ASGI scope state; otherwise client IP
  is used. `X-Forwarded-For` is intentionally not trusted.
- YAML is validated at startup with Pydantic.
- State is bounded by `max_tracked_keys`; expired keys are reclaimed opportunistically.

## Known limitations (do not hide these)

| Failure mode | Behavior | What changes with infrastructure |
|---|---|---|
| Process restart | All counters reset | Redis or API gateway for persistent/shared state |
| Horizontal scaling | Each worker/task has independent counters; effective allowance can multiply by replica count | Central atomic store, e.g. Redis Lua script |
| Memory growth | Unique identities can create keys | TTL pruning, bounded key count, 503 on capacity exhaustion |
| Spoofed identity | Caller can rotate org IDs if headers are trusted | Derive identity from authenticated claims |
| Multiple event loops/processes | Lock is local; no cross-process coordination | Distributed atomic backend |
| Config rollout | Workers can briefly use different versions | Versioned policy snapshots / centralized config |
| Lock contention | All decisions serialize through one lock | Sharded state/locks or external backend |

This is suitable for local development, demos and a single-process service. It is
**not a distributed quota/security boundary**. With three ECS tasks, each task
can independently admit its configured allowance.

## Production evolution

Keep the middleware and `RateLimiter` protocol; replace only the decision store.
A Redis implementation should use one Lua script to prune, check all relevant
buckets and append events atomically. Separate Redis commands can race. API
Gateway/WAF can add edge-level throttling, while application quotas remain
organization-aware. DynamoDB is possible for coarse quotas but needs careful
conditional-write/hot-key design.

## Operational notes

Use a trusted authentication layer before this middleware. Do not trust arbitrary
organization or forwarded-IP headers. Do not log raw customer identifiers.
Add health-check exemptions deliberately. Rate limiting is not authentication,
authorization, or DDoS protection.

## Tests

`pytest -q` and `ruff check .`
