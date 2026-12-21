"""Acceptance tests exercise the shipped YAML and demonstration app."""
import asyncio

import pytest
from httpx import ASGITransport, AsyncClient

from examples.app import create_app

STANDARD = {"Authorization": "Bearer demo-standard-key"}
PREMIUM = {"Authorization": "Bearer demo-premium-key"}
SECOND = {"Authorization": "Bearer demo-standard-2-key"}


@pytest.fixture
async def client():
    app = create_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


async def test_premium_exactly_500_in_rolling_window(client):
    responses = await asyncio.gather(
        *(client.get("/items", headers=PREMIUM) for _ in range(501))
    )
    assert sum(r.status_code == 200 for r in responses) == 500
    rejected = [r for r in responses if r.status_code == 429]
    assert len(rejected) == 1
    assert rejected[0].json()["error"]["limit"] == 500
    assert rejected[0].json()["error"]["policy"] == "organization:premium"
    assert int(rejected[0].headers["Retry-After"]) in range(1, 61)
    assert (await client.get("/items", headers=STANDARD)).status_code == 200


async def test_standard_exactly_100_and_isolation(client):
    responses = [await client.get("/items", headers=STANDARD) for _ in range(101)]
    assert all(r.status_code == 200 for r in responses[:100])
    assert responses[100].status_code == 429
    assert (await client.get("/items", headers=SECOND)).status_code == 200
    assert (await client.get("/items", headers=PREMIUM)).status_code == 200


async def test_write_quota_is_shared_across_methods_and_rejection_not_charged(client):
    for _ in range(100):
        assert (await client.post("/items", headers=PREMIUM)).status_code == 200
    rejected = await client.delete("/items/1", headers=PREMIUM)
    assert rejected.status_code == 429
    assert rejected.json()["error"]["policy"] == "endpoint:write"
    assert rejected.json()["error"]["limit"] == 100
    read = await client.get("/items", headers=PREMIUM)
    assert read.status_code == 200
    assert read.headers["RateLimit-Remaining"] == "399"


async def test_untrusted_identity_and_health(client):
    assert (await client.get("/items", headers={"X-Organization-ID": "premium"})).status_code == 401
    assert (await client.get("/health")).status_code == 200
    response = await client.get("/items", headers={**STANDARD, "X-Organization-ID": "premium"})
    assert response.status_code == 200
    assert response.headers["RateLimit-Limit"] == "100"


async def test_organization_limit_includes_reads_and_writes(client):
    for _ in range(20):
        assert (await client.post("/items", headers=STANDARD)).status_code == 200
    assert (await client.post("/items", headers=STANDARD)).status_code == 429
    for _ in range(80):
        assert (await client.get("/items", headers=STANDARD)).status_code == 200
    rejected = await client.get("/items", headers=STANDARD)
    assert rejected.status_code == 429
    assert rejected.json()["error"]["policy"] == "organization:standard"


async def test_capacity_returns_503_not_429():
    from rate_limiter.config import load_config

    config = load_config("config/rate_limits.yaml")
    config.max_tracked_keys = 1
    app = create_app(config)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        response = await c.get("/items", headers=STANDARD)
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "rate_limiter_capacity_exhausted"
        assert int(response.headers["Retry-After"]) >= 1
