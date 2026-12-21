import pytest
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient

from rate_limiter.config import RateLimitConfig
from rate_limiter.limiter import InMemorySlidingWindowLimiter
from rate_limiter.middleware import RateLimitMiddleware


@pytest.mark.asyncio
async def test_write_policy_returns_429_and_retry_after():
    config = RateLimitConfig.model_validate({
        "window_seconds": 60, "default_tier": "standard",
        "tiers": {"standard": {"requests": 100}},
        "endpoint_policies": [{
            "name": "write", "methods": ["POST"], "path_prefix": "/items",
            "requests": 1
        }]
    })
    app = FastAPI()
    app.add_middleware(
        RateLimitMiddleware, limiter=InMemorySlidingWindowLimiter(config),
        tier_resolver=lambda _org: "standard"
    )
    calls = 0

    @app.middleware("http")
    async def verified_identity(request: Request, call_next):
        request.state.org_id = "test-org"
        return await call_next(request)

    @app.post("/items")
    async def create_item():
        nonlocal calls
        calls += 1
        return {"ok": True}
    transport = ASGITransport(app=app, client=("127.0.0.1", 12345))
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        first = await client.post("/items")
        second = await client.post("/items")
    assert first.status_code == 200
    assert second.status_code == 429
    assert calls == 1
    assert second.headers["cache-control"] == "no-store"
    assert second.headers["retry-after"].isdigit()
    assert second.json()["error"]["policy"] == "endpoint:write"
