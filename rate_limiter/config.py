from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator


class TierLimit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    requests: int = Field(gt=0)


class EndpointPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1)
    methods: list[str] = Field(min_length=1)
    path_prefix: str = Field(min_length=1)
    requests: int = Field(gt=0)

    @model_validator(mode="after")
    def normalize_methods(self):
        self.methods = [method.upper() for method in self.methods]
        return self


class RateLimitConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    window_seconds: int = Field(default=60, gt=0)
    default_tier: str
    tiers: dict[str, TierLimit]
    endpoint_policies: list[EndpointPolicy] = Field(default_factory=list)
    max_tracked_keys: int = Field(default=10000, gt=0)

    @model_validator(mode="after")
    def validate_policy(self):
        if self.default_tier not in self.tiers:
            raise ValueError("default_tier must exist in tiers")
        names = [p.name for p in self.endpoint_policies]
        if len(names) != len(set(names)):
            raise ValueError("endpoint policy names must be unique")
        return self


def load_config(path: str | Path) -> RateLimitConfig:
    with Path(path).open(encoding="utf-8") as stream:
        return RateLimitConfig.model_validate(yaml.safe_load(stream))
