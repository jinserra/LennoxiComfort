"""Shared test fixtures."""

import json
from pathlib import Path

FIXTURES = Path(__file__).parent / "fixtures"


def load_fixture_json(name: str):
    """Load a sanitized API response from tests/fixtures."""
    return json.loads((FIXTURES / name).read_text())
