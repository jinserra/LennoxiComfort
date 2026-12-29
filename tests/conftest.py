"""Shared test fixtures."""

import json
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"


def load_fixture_json(name: str):
    """Load a sanitized API response from tests/fixtures."""
    return json.loads((FIXTURES / name).read_text())


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    """Let the coordinator's waits pass at once. Returns the seconds waited so far."""
    import asyncio
    import time

    from custom_components.myicomfort import coordinator

    waited = [0.0]

    async def sleep(seconds):
        waited[0] += seconds
        await asyncio.sleep(0)

    monkeypatch.setattr(coordinator, "_now", lambda: time.monotonic() + waited[0], raising=False)
    monkeypatch.setattr(coordinator, "_sleep", sleep, raising=False)
    return waited
