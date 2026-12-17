import json
from collections.abc import Callable
from typing import Any

from starlette.types import ASGIApp, Receive, Scope, Send

from .config import RateLimitConfig
from .limiter import Bucket, InMemorySlidingWindowLimiter

TierResolver = Callable[[str], str]


class RateLimitMiddleware:
    def __init__(
        self, app: ASGIApp, limiter: InMemorySlidingWindowLimiter,
        tier_resolver: TierResolver | None = None
    ):
        self.app = app
        self.limiter = limiter
        self.config: RateLimitConfig = limiter.config
        self.tier_resolver = tier_resolver or (
            lambda _org: self.config.default_tier
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        org_id = self._organization_id(scope)
        requested_tier = self.tier_resolver(org_id)
        tier_name = requested_tier if requested_tier in self.config.tiers else self.config.default_tier
        tier = self.config.tiers[tier_name]
        method, path = scope["method"].upper(), scope.get("path", "/")
        buckets = [Bucket(
            key=f"org:{org_id}:tier:{tier_name}",
            limit=tier.requests, policy=f"organization:{tier_name}"
        )]
        for policy in self.config.endpoint_policies:
            prefix = policy.path_prefix.rstrip("/") or "/"
            matches_path = path == prefix or path.startswith(prefix + "/")
            if method in policy.methods and matches_path:
                buckets.append(Bucket(
                    key=f"org:{org_id}:endpoint:{policy.name}",
                    limit=policy.requests, policy=f"endpoint:{policy.name}"
                ))

        decision = await self.limiter.check(buckets)
        if decision.capacity_exhausted:
            await self._respond(send, 503, {
                "error": {
                    "code": "rate_limiter_capacity_exhausted",
                    "message": "Rate limiter capacity is exhausted; retry later."
                }
            }, {"Retry-After": "1"})
            return

        if not decision.allowed:
            await self._respond(send, 429, {
                "error": {
                    "code": "rate_limit_exceeded",
                    "message": f"Request limit exceeded for {decision.policy}.",
                    "limit": decision.limit,
                    "window_seconds": self.config.window_seconds,
                    "policy": decision.policy
                }
            }, {
                "Retry-After": str(decision.retry_after or 1),
                "RateLimit-Limit": str(decision.limit or 0),
                "RateLimit-Remaining": "0",
                "RateLimit-Reset": str(decision.reset_after or 1)
            })
            return

        await self.app(scope, receive, send)

    @staticmethod
    def _organization_id(scope: Scope) -> str:
        state: dict[str, Any] = scope.setdefault("state", {})
        if state.get("org_id"):
            return str(state["org_id"])
        client = scope.get("client")
        return f"ip:{client[0] if client else 'unknown'}"

    @staticmethod
    async def _respond(send: Send, status: int, body: dict, headers: dict[str, str]):
        payload = json.dumps(body, separators=(",", ":")).encode()
        response_headers = [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(payload)).encode())
        ]
        response_headers.extend(
            (name.lower().encode("latin-1"), value.encode("latin-1"))
            for name, value in headers.items()
        )
        await send({"type": "http.response.start", "status": status, "headers": response_headers})
        await send({"type": "http.response.body", "body": payload})
