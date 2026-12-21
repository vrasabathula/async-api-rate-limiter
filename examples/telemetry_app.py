"""Opt-in demo server; bind to loopback only. Never expose these public tokens."""

from examples.app import create_app

app = create_app(demo_telemetry=True)
