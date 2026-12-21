import pytest
from pydantic import ValidationError

from rate_limiter.config import EndpointPolicy, RateLimitConfig


def valid_config():
    return {
        "default_tier": "standard",
        "tiers": {"standard": {"requests": 100}, "premium": {"requests": 500}},
        "organization_tiers": {"org1": "premium"},
        "endpoint_policies": [{
            "name": "sync", "methods": ["post"], "path_prefix": "/sync/",
            "requests": 20, "tier_requests": {"premium": 50}
        }]
    }


def test_endpoint_prefix_is_segment_aware():
    policy = EndpointPolicy.model_validate(valid_config()["endpoint_policies"][0])
    assert policy.matches("POST", "/sync")
    assert policy.matches("POST", "/sync/123")
    assert not policy.matches("POST", "/sync-other")
    assert not policy.matches("GET", "/sync")
    assert policy.limit_for("standard") == 20
    assert policy.limit_for("premium") == 50


def test_root_prefix_matches_all_paths():
    policy = EndpointPolicy(name="read", methods=["get"], path_prefix="/", requests=100)
    assert policy.matches("GET", "/")
    assert policy.matches("GET", "/items/123")


@pytest.mark.parametrize("override", [
    {"window_seconds": 0},
    {"max_tracked_keys": -1},
    {"max_tracked_events": 0},
    {"default_tier": "missing"},
    {"organization_tiers": {"org": "missing"}},
    {"tiers": {"standard": {"requests": True}}},
    {"exempt_paths": ["health"]},
])
def test_invalid_config_rejected(override):
    with pytest.raises(ValidationError):
        RateLimitConfig.model_validate(valid_config() | override)


@pytest.mark.parametrize("override", [
    {"path_prefix": "items"},
    {"tier_requests": {"missing": 20}},
    {"tier_requests": {"premium": 0}},
    {"tier_requests": {"premium": True}},
    {"methods": [""]},
])
def test_invalid_endpoint_policy_rejected(override):
    cfg = valid_config()
    cfg["endpoint_policies"][0].update(override)
    with pytest.raises(ValidationError):
        RateLimitConfig.model_validate(cfg)


def test_duplicate_policy_names_rejected():
    cfg = valid_config()
    cfg["endpoint_policies"].append(cfg["endpoint_policies"][0])
    with pytest.raises(ValidationError):
        RateLimitConfig.model_validate(cfg)
