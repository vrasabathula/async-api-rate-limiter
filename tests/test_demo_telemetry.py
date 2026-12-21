import asyncio

from httpx import ASGITransport, AsyncClient

from examples.app import create_app

PREMIUM = {"Authorization": "Bearer demo-premium-key"}
NORMAL = {"Authorization": "Bearer demo-standard-key"}
WRITE = {"Authorization": "Bearer demo-standard-2-key"}


async def test_live_demo_telemetry_captures_actual_http_and_excludes_control_reads():
    app = create_app(demo_telemetry=True)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        assert (await c.get("/demo")).status_code == 200
        assert (await c.get("/health")).status_code == 200
        assert (await c.get("/demo/telemetry")).json()["totals"]["requests"] == 0
        results = await asyncio.gather(
            *(c.get("/items", headers=PREMIUM) for _ in range(550)),
            *(c.get("/items", headers=NORMAL) for _ in range(30)),
            *(c.post("/items", headers=WRITE) for _ in range(25))
        )
        assert sum(r.status_code == 200 for r in results) == 550
        assert sum(r.status_code == 429 for r in results) == 55

        d = (await c.get("/demo/telemetry")).json()
        assert d["totals"] == {
            "requests": 605, "admitted": 550, "rate_limited": 55,
            "http_2xx": 550, "other": 0
        }
        orgs = {org["org"]: org for org in d["by_org"]}
        assert orgs["demo-premium"]["admitted"] == 500
        assert orgs["demo-premium"]["rate_limited"] == 50
        assert orgs["demo-standard"]["admitted"] == 30
        assert orgs["demo-standard"]["rate_limited"] == 0
        assert orgs["demo-standard-2"]["admitted"] == 20
        assert orgs["demo-standard-2"]["rate_limited"] == 5
        assert d["latest_rejection"]["retry_after"] >= 1
        assert d["latest_rejection"]["status"] == 429
        assert d["response_p95_ms"] is not None
        assert d["limiter_p95_ms"] is not None
        assert d["store"]["allowed"] == 550
        assert d["store"]["rate_limited"] == 55
        assert len(d["recent_events"]) == 20


async def test_telemetry_is_opt_in_and_still_requires_identity_for_api_requests():
    app = create_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        assert (await c.get("/demo", headers=PREMIUM)).status_code == 404
        assert (await c.get("/demo/telemetry", headers=PREMIUM)).status_code == 404
    app = create_app(demo_telemetry=True)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        assert (await c.get("/items")).status_code == 401
        d = (await c.get("/demo/telemetry")).json()
        assert d["totals"]["other"] == 1
        assert d["totals"]["admitted"] == 0
