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


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


async def test_exact_sliding_window_boundary_and_rounding(config):
    clock = Clock()
    limiter = InMemorySlidingWindowLimiter(config, clock=clock)
    buckets = [Bucket("org", 2, "org")]
    assert (await limiter.check(buckets)).allowed
    clock.advance(20)
    assert (await limiter.check(buckets)).allowed
    clock.advance(39.9999)
    decision = await limiter.check(buckets)
    assert not decision.allowed
    assert decision.retry_after == 1
    clock.advance(0.0001)
    assert (await limiter.check(buckets)).allowed
    assert not (await limiter.check(buckets)).allowed


async def test_success_headers_use_tightest_absolute_headroom(config):
    limiter = InMemorySlidingWindowLimiter(config)
    decision = await limiter.check([Bucket("org", 500, "org"), Bucket("write", 1, "write")])
    assert decision.policy == "write"
    assert decision.remaining == 0
    assert decision.limit == 1


async def test_both_limits_block_and_retry_after_latest_expiry(config):
    clock = Clock()
    limiter = InMemorySlidingWindowLimiter(config, clock=clock)
    org, write = Bucket("org", 2, "org"), Bucket("write", 1, "write")
    assert (await limiter.check([org])).allowed
    clock.advance(10)
    assert (await limiter.check([org, write])).allowed
    assert (await limiter.check([org, write])).violated_policies == ("org", "write")
    assert (await limiter.check([org, write])).retry_after == 60
    clock.advance(50)
    denied = await limiter.check([org, write])
    assert denied.policy == "write"
    assert denied.retry_after == 10
    clock.advance(10)
    assert (await limiter.check([org, write])).allowed


async def test_tier_downgrade_keeps_history_and_waits_for_enough_expiries(config):
    clock = Clock()
    limiter = InMemorySlidingWindowLimiter(config, clock=clock)
    for _ in range(3):
        assert (await limiter.check([Bucket("org", 5, "premium")])).allowed
        clock.advance(10)
    decision = await limiter.check([Bucket("org", 1, "standard")])
    assert decision.retry_after == 50  # latest admitted request at t=120 expires at t=180
    assert not decision.allowed


async def test_key_and_event_bounds_and_stale_cleanup(config):
    config.max_tracked_keys = 2
    config.max_tracked_events = 2
    clock = Clock()
    limiter = InMemorySlidingWindowLimiter(config, clock=clock)
    assert (await limiter.check([Bucket("one", 10, "one")])).allowed
    assert (await limiter.check([Bucket("two", 10, "two")])).allowed
    assert (await limiter.check([Bucket("three", 10, "three")])).capacity_exhausted
    assert (await limiter.check([Bucket("one", 10, "one")])).capacity_exhausted
    stats = await limiter.stats()
    assert (stats.tracked_keys, stats.tracked_events) == (2, 2)
    clock.advance(60)
    assert (await limiter.check([Bucket("three", 10, "three")])).allowed
    stats = await limiter.stats()
    assert (stats.tracked_keys, stats.tracked_events) == (1, 1)
    assert stats.capacity_rejected == 2


async def test_capacity_failure_never_partially_charges(config):
    config.max_tracked_events = 1
    limiter = InMemorySlidingWindowLimiter(config)
    rejected = await limiter.check([Bucket("org", 10, "org"), Bucket("write", 2, "write")])
    assert rejected.capacity_exhausted
    stats = await limiter.stats()
    assert stats.tracked_keys == stats.tracked_events == 0


async def test_restart_and_horizontal_scaling_are_independent(config):
    clock = Clock()
    one = InMemorySlidingWindowLimiter(config, clock=clock)
    two = InMemorySlidingWindowLimiter(config, clock=clock)
    bucket = [Bucket("org", 2, "org")]
    for replica in (one, two):
        assert (await replica.check(bucket)).allowed
        assert (await replica.check(bucket)).allowed
        assert not (await replica.check(bucket)).allowed
    # Four aggregate admissions on two replicas, despite quota 2.
    restarted = InMemorySlidingWindowLimiter(config, clock=clock)
    assert (await restarted.check(bucket)).allowed


async def test_invalid_input_cannot_create_duplicate_bucket_charges(config):
    limiter = InMemorySlidingWindowLimiter(config)
    for buckets in ([], [Bucket("x", 0, "x")], [Bucket("x", 2, "x"), Bucket("x", 2, "y")]):
        with pytest.raises(ValueError):
            await limiter.check(buckets)
    assert (await limiter.stats()).tracked_events == 0
