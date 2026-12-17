from fastapi import FastAPI, Request

from rate_limiter.config import load_config
from rate_limiter.limiter import InMemorySlidingWindowLimiter
from rate_limiter.middleware import RateLimitMiddleware

config = load_config("config/rate_limits.yaml")
limiter = InMemorySlidingWindowLimiter(config)
app = FastAPI()
app.add_middleware(
    RateLimitMiddleware, limiter=limiter,
    tier_resolver=lambda _org: "standard"  # Demo; use verified claims in production.
)

@app.middleware("http")
async def demo_identity(request: Request, call_next):
    # Demo only. Replace with authenticated organization identity.
    request.scope.setdefault("state", {})["org_id"] = request.headers.get(
        "X-Organization-ID", "demo-org"
    )
    return await call_next(request)

@app.get("/items")
async def list_items():
    return {"items": ["one", "two"]}

@app.post("/items")
async def create_item():
    return {"created": True}
