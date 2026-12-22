"""Shared test fixtures."""

import json
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Allow Home Assistant to load the integration under test."""
    yield


def load_fixture_json(name: str):
    """Load a sanitized API response from tests/fixtures."""
    return json.loads((FIXTURES / name).read_text())
