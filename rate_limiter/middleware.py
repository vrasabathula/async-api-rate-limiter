"""Framework-independent, pure ASGI rate-limiting middleware."""

import json
import time
from collections.abc import Callable

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .limiter import Bucket, Decision, RateLimiter

TierResolver = Callable[[str], str]


class RateLimitMiddleware:
    def __init__(
        self, app: ASGIApp, limiter: RateLimiter,
        tier_resolver: TierResolver | None = None
    ):
        self.app = app
        self.limiter = limiter
        self.config = limiter.config
        self.tier_resolver = tier_resolver or self.config.tier_for

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        method, path = scope["method"].upper(), scope.get("path", "/")
        if path in self.config.exempt_paths and method in {"GET", "HEAD"}:
            await self.app(scope, receive, send)
            return

        # A trusted upstream authentication layer must populate this value.
        org_id = scope.get("state", {}).get("org_id")
        if not isinstance(org_id, str) or not org_id.strip() or len(org_id) > 128:
            await self._respond(send, 401, {
                "error": {
                    "code": "organization_identity_required",
                    "message": "An authenticated organization is required."
                }
            }, {"WWW-Authenticate": "Bearer"})
            return

        tier_name = self.tier_resolver(org_id)
        if tier_name not in self.config.tiers:
            await self._respond(send, 503, {
                "error": {
                    "code": "rate_limit_policy_unavailable",
                    "message": "Rate limit policy is unavailable."
                }
            }, {"Retry-After": "5"})
            return

        tier = self.config.tiers[tier_name]
        # Tuple keys avoid string-delimiter collisions. Tier is deliberately not
        # part of the identity: changing a tier cannot reset a client's history.
        buckets = [Bucket(
            key=("org", org_id), limit=tier.requests, policy=f"organization:{tier_name}"
        )]
        for policy in self.config.endpoint_policies:
            if policy.matches(method, path):
                buckets.append(Bucket(
                    key=("endpoint", org_id, policy.name),
                    limit=policy.limit_for(tier_name), policy=f"endpoint:{policy.name}"
                ))

        started = time.perf_counter()
        decision = await self.limiter.check(buckets)
        # Request-scoped metadata for trusted outer telemetry/monitoring adapters.
        scope.setdefault("state", {})["rate_limit_observation"] = (
            decision, (time.perf_counter() - started) * 1000
        )
        if decision.capacity_exhausted:
            await self._respond(send, 503, {
                "error": {
                    "code": "rate_limiter_capacity_exhausted",
                    "message": "Rate limiter capacity is exhausted; retry later."
                }
            }, {"Retry-After": str(decision.retry_after or 1)})
            return

        if not decision.allowed:
            await self._respond(send, 429, {
                "error": {
                    "code": "rate_limit_exceeded",
                    "message": f"Request limit exceeded for {decision.policy}.",
                    "limit": decision.limit,
                    "window_seconds": self.config.window_seconds,
                    "policy": decision.policy,
                    "violated_policies": decision.violated_policies,
                    "retry_after": decision.retry_after
                }
            }, {
                **self._quota_headers(decision),
                "Retry-After": str(decision.retry_after or 1)
            })
            return

        quota_headers = self._quota_headers(decision)

        async def send_with_quota(message: Message) -> None:
            if message["type"] == "http.response.start":
                encoded = [(k.lower().encode("ascii"), v.encode("ascii"))
                           for k, v in quota_headers.items()]
                owned = {key for key, _ in encoded}
                message = {
                    **message,
                    "headers": [
                        (k, v) for k, v in message.get("headers", []) if k.lower() not in owned
                    ] + encoded
                }
            await send(message)

        await self.app(scope, receive, send_with_quota)

    @staticmethod
    def _quota_headers(decision: Decision) -> dict[str, str]:
        return {
            "RateLimit-Limit": str(decision.limit),
            "RateLimit-Remaining": str(decision.remaining),
            "RateLimit-Reset": str(decision.reset_after)
        }

    @staticmethod
    async def _respond(
        send: Send, status: int, body: dict, headers: dict[str, str] | None = None
    ) -> None:
        payload = json.dumps(body, separators=(",", ":")).encode("utf-8")
        response_headers = [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(payload)).encode()),
            (b"cache-control", b"no-store")
        ]
        response_headers.extend(
            (name.lower().encode("ascii"), value.encode("ascii"))
            for name, value in (headers or {}).items()
        )
        await send({"type": "http.response.start", "status": status, "headers": response_headers})
        await send({"type": "http.response.body", "body": payload})
