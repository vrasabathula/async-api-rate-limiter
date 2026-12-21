# Development and AI collaboration log

This is a factual AI-assisted implementation log, **not** a transcript of the
candidate's video and not evidence that the candidate personally reviewed or
made decisions that have not yet happened.

## Observed baseline (repository main, commit 368d35c)

Git metadata records Copilot as a co-author of the baseline commit.

- Original tests: 5 passed, lint passed. They did not exercise the real premium
  demo configuration.
- Reproduced 101 sequential GETs using a nominal premium organization header:
  100 admitted, request 101 returned 429 with policy `organization:standard`,
  limit 100. The demo resolver always returned standard. The read endpoint
  policy also imposed 100 on every tier, independently of the org quota.
- Reproduced an admission with an organization bucket of 500 and a write
  bucket of 1. The old decision returned limit 500 and remaining 499 after the
  only write slot was used. Selecting the least-utilized bucket did not report
  the actual headroom for another identical request.
- The initial design discussion suggested token bucket as one option. The
  existing repository was already an exact sliding-window log. The final
  implementation preserves the rolling-window contract instead of switching
  algorithms just to add novelty.

## Iteration prompted by the user

User asked to finish the existing project with a functioning **500-request
premium tier** and local execution, not merely a design explanation. That
redirected the work from inspecting `limiter.py` to testing the whole middleware,
including tier resolution and the shipped YAML.

Acceptance criteria were made concrete: 500 successful premium reads then
one 429 in the same rolling window; standard isolation; lower write quotas;
rejected writes do not consume organization allowance; no spoofed identity.
The original app lacked a factory for isolated tests, so the new acceptance
test initially failed at import. A factory and tier-specific policies replaced
the hard-coded standard resolver.

The user-facing success header bug was fixed by reporting least absolute
headroom, and the clock/Retry-After handling was made deterministic. The
store now bounds both keys and timestamp counts and preserves live history
when capacity is full. An explicit trusted-identity requirement replaced
implicit IP fallback. The existing middleware test initially got 401 after
that change; the test was updated to insert trusted identity and assert the
handler is not executed on rejection. A separate test verifies 401.

## Validation

- A fresh virtual environment installed successfully with `pip install -e ".[dev]"`.
- 34 tests passed locally; Ruff passed (Python 3.12; existing CI targets 3.11).
- The first live Uvicorn smoke test encountered an inherited SOCKS proxy. The
  smoke client was changed to `trust_env=False` because it only calls loopback;
  no proxy package or external traffic is needed. The repeated live test passed:
  premium GET 500/1 (admitted/rejected), standard GET 100/1, and standard
  POST 20/1, each 429 including Retry-After.
- Reproduce with `python -m examples.smoke_test` against a fresh server.
- Deliberately tested two limiter instances and a new instance to demonstrate
  the actual restart/scaling failure rather than pretending it is fixed.

## Candidate review before submission

Use this log to identify facts you can independently verify. Run the tests,
review the diff, and choose a specific AI recommendation or implementation
that you actually disagree with or want to refine. For example, evaluate the
trade-off between exact rolling-window semantics and a token bucket, the
tightest bucket header, or whether 503 under memory pressure is appropriate.
Record your own reasoning and any change/test you made. Do not claim the
AI's review as your personal disagreement unless you actually evaluated it.
Speak in your own words on video rather than reading an AI-authored script.


## Live demo iteration

User asked how to demonstrate API rate capture and telemetry without presenting
test cases. Added a separate opt-in `examples.telemetry_app` with a localhost
dashboard, real HTTP traffic controls, an actual response observer, bounded
telemetry, and JSON export. Keeping this in the demo adapter avoids exposing
unauthenticated telemetry in the normal app.

Verified with a real Uvicorn server and HTTP requests: 550 premium GETs,
30 normal GETs, and 25 standard POSTs produced 605 completed responses,
550 admitted, and 55 HTTP 429; server/store counts matched. The last rejection
reported `endpoint:write` with Retry-After, and the response and limiter p95
metrics were populated. Two additional automated telemetry tests pass
(36 total); Ruff and JavaScript syntax check passed. The environment's
Chromium executable is missing its browser binary, so an actual browser
render/click/download could not be verified here. The live API and telemetry
JSON were verified separately.
