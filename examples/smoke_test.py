"""Run against a freshly started, single-worker local server (no external services)."""

import asyncio
from collections import Counter

import httpx

from examples.app import DEMO_TOKENS

BASE_URL = "http://127.0.0.1:8000"


async def assert_limit(
    client: httpx.AsyncClient, token: str, method: str, limit: int, expected_policy: str
) -> None:
    assert token in DEMO_TOKENS
    headers = {"Authorization": f"Bearer {token}"}
    counts: Counter[int] = Counter()
    for index in range(limit + 1):
        response = await client.request(method, "/items", headers=headers)
        counts[response.status_code] += 1
        if index < limit:
            assert response.status_code == 200, (
                f"{token}: expected admission {index + 1}, got {response.status_code}; "
                "restart the server before repeating the demo."
            )
        else:
            assert response.status_code == 429, response.text
            error = response.json()["error"]
            assert error["limit"] == limit and error["policy"] == expected_policy, error
            assert 1 <= int(response.headers["Retry-After"]) <= 60
            print(
                f"{token} {method}: {counts[200]} allowed, {counts[429]} rejected; "
                f"policy={error['policy']}; Retry-After={response.headers['Retry-After']}s"
            )


async def main() -> None:
    async with httpx.AsyncClient(base_url=BASE_URL, timeout=10, trust_env=False) as client:
        health = await client.get("/health")
        health.raise_for_status()
        missing_identity = await client.get(
            "/items", headers={"X-Organization-ID": "demo-premium"}
        )
        assert missing_identity.status_code == 401
        await assert_limit(client, "demo-premium-key", "GET", 500, "organization:premium")
        await assert_limit(client, "demo-standard-key", "GET", 100, "organization:standard")
        await assert_limit(client, "demo-standard-2-key", "POST", 20, "endpoint:write")
    print("PASS: live HTTP middleware, exact quotas, tenant isolation and identity checks.")


if __name__ == "__main__":
    asyncio.run(main())
