"""Validated startup-time policy configuration."""

from pathlib import Path
from typing import Annotated

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator


class TierLimit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    requests: int = Field(strict=True, gt=0)


class EndpointPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1)
    methods: list[str] = Field(min_length=1)
    path_prefix: str = Field(min_length=1)
    requests: int = Field(strict=True, gt=0)
    tier_requests: dict[str, Annotated[int, Field(strict=True, gt=0)]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def normalize_policy(self):
        self.methods = [method.upper() for method in self.methods]
        if any(not method.isascii() or not method.isalpha() for method in self.methods):
            raise ValueError("methods must be HTTP method names")
        if not self.path_prefix.startswith("/") or any(c in self.path_prefix for c in "?#"):
            raise ValueError("path_prefix must be an absolute path without query or fragment")
        self.path_prefix = self.path_prefix.rstrip("/") or "/"
        return self

    def matches(self, method: str, path: str) -> bool:
        return method in self.methods and (
            self.path_prefix == "/"
            or path == self.path_prefix
            or path.startswith(self.path_prefix + "/")
        )

    def limit_for(self, tier: str) -> int:
        return self.tier_requests.get(tier, self.requests)


class RateLimitConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    window_seconds: int = Field(default=60, strict=True, gt=0)
    default_tier: str
    tiers: dict[str, TierLimit]
    organization_tiers: dict[str, str] = Field(default_factory=dict)
    endpoint_policies: list[EndpointPolicy] = Field(default_factory=list)
    exempt_paths: list[str] = Field(default_factory=list)
    max_tracked_keys: int = Field(default=10000, strict=True, gt=0)
    max_tracked_events: int = Field(default=200000, strict=True, gt=0)
    cleanup_interval_seconds: int = Field(default=5, strict=True, gt=0)

    @model_validator(mode="after")
    def validate_policy(self):
        if self.default_tier not in self.tiers:
            raise ValueError("default_tier must exist in tiers")
        if any(not org.strip() or len(org) > 128 for org in self.organization_tiers):
            raise ValueError("organization IDs must be 1-128 characters")
        if set(self.organization_tiers.values()) - self.tiers.keys():
            raise ValueError("organization_tiers references an unknown tier")
        names = [p.name for p in self.endpoint_policies]
        if len(names) != len(set(names)):
            raise ValueError("endpoint policy names must be unique")
        if any(set(policy.tier_requests) - self.tiers.keys() for policy in self.endpoint_policies):
            raise ValueError("endpoint policy references an unknown tier")
        if any(not path.startswith("/") or "?" in path or "#" in path for path in self.exempt_paths):
            raise ValueError("exempt_paths must contain exact absolute paths")
        return self

    def tier_for(self, org_id: str) -> str:
        return self.organization_tiers.get(org_id, self.default_tier)


def load_config(path: str | Path) -> RateLimitConfig:
    with Path(path).open(encoding="utf-8") as stream:
        return RateLimitConfig.model_validate(yaml.safe_load(stream))
