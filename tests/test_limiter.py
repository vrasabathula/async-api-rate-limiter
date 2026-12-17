import asyncio

import pytest

from rate_limiter.config import RateLimitConfig
from rate_limiter.limiter import Bucket, InMemorySlidingWindowLimiter


@pytest.fixture
def config():
    return RateLimitConfig.model_validate({
        "window_seconds": 60, "default_tier": "standard",
        "tiers": {"standard": {"requests": 2}, "premium": {"requests": 5}},
        "endpoint_policies": [], "max_tracked_keys": 10
    })

@pytest.mark.asyncio
async def test_limit_and_rejection(config):
    limiter = InMemorySlidingWindowLimiter(config)
    bucket = [Bucket("org:1", 2, "organization:standard")]
    assert (await limiter.check(bucket)).allowed
    assert (await limiter.check(bucket)).allowed
    rejected = await limiter.check(bucket)
    assert not rejected.allowed
    assert rejected.policy == "organization:standard"
    assert rejected.retry_after >= 1

@pytest.mark.asyncio
async def test_multi_bucket_check_is_atomic(config):
    limiter = InMemorySlidingWindowLimiter(config)
    org, write = Bucket("org", 10, "organization"), Bucket("write", 1, "endpoint:write")
    assert (await limiter.check([org, write])).allowed
    assert not (await limiter.check([org, write])).allowed
    assert len(limiter._events["org"]) == 1

@pytest.mark.asyncio
async def test_concurrent_requests_never_overshoot(config):
    limiter = InMemorySlidingWindowLimiter(config)
    bucket = [Bucket("org", 5, "organization")]
    results = await asyncio.gather(*(limiter.check(bucket) for _ in range(30)))
    assert sum(result.allowed for result in results) == 5

@pytest.mark.asyncio
async def test_key_capacity_is_bounded(config):
    config.max_tracked_keys = 1
    limiter = InMemorySlidingWindowLimiter(config)
    assert (await limiter.check([Bucket("one", 10, "one")])).allowed
    assert (await limiter.check([Bucket("two", 10, "two")])).capacity_exhausted
