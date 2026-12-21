"""Local demonstration ONLY. The three demo credentials are intentionally public."""

import os
from pathlib import Path

from fastapi import FastAPI
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

from rate_limiter.config import RateLimitConfig, load_config
from rate_limiter.limiter import InMemorySlidingWindowLimiter
from rate_limiter.middleware import RateLimitMiddleware

DEMO_TOKENS = {
    "demo-standard-key": "demo-standard",
    "demo-standard-2-key": "demo-standard-2",
    "demo-premium-key": "demo-premium"
}
DEFAULT_CONFIG = Path(__file__).resolve().parents[1] / "config" / "rate_limits.yaml"


class DemoIdentityMiddleware:
    """Replace this entire adapter with real JWT/API-key authentication in production."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            auth = Headers(scope=scope).get("authorization", "")
            scheme, _, credential = auth.partition(" ")
            identity = DEMO_TOKENS.get(credential) if scheme.lower() == "bearer" else None
            scope.setdefault("state", {})["org_id"] = identity
        await self.app(scope, receive, send)


def create_app(config: RateLimitConfig | None = None) -> FastAPI:
    if config is None:
        config = load_config(os.environ.get("RATE_LIMIT_CONFIG", str(DEFAULT_CONFIG)))
    limiter = InMemorySlidingWindowLimiter(config)
    app = FastAPI(title="Rate Limiter — Local Demo", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.limiter = limiter
    app.add_middleware(RateLimitMiddleware, limiter=limiter)
    # Starlette runs the most recently added user middleware first.
    app.add_middleware(DemoIdentityMiddleware)

    @app.get("/health")
    async def health():
        return {"status": "ok"}

    @app.get("/items")
    async def list_items():
        return {"items": ["one", "two"]}

    @app.post("/items")
    async def create_item():
        return {"created": True}

    @app.put("/items/{item_id}")
    @app.patch("/items/{item_id}")
    async def update_item(item_id: str):
        return {"updated": item_id}

    @app.delete("/items/{item_id}")
    async def delete_item(item_id: str):
        return {"deleted": item_id}

    return app


app = create_app()
