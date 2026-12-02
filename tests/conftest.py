"""Test configuration: job-board APIs are served from saved JSON fixtures.

No test touches the network. The fixtures in tests/fixtures/ are trimmed copies
of real responses captured on 2026-11-18 from Remotive, Himalayas, Jobicy and
Arbeitnow (job descriptions shortened), plus one real posting each from the
Greenhouse, Lever and Ashby public posting APIs.
"""

import json
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"

SOURCE_FIXTURES = {
    "remotive": "remotive.json",
    "himalayas": "himalayas_search.json",
    "jobicy": "jobicy.json",
    "arbeitnow": "arbeitnow.json",
}


def load_fixture(name: str):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def offline_job_sources(monkeypatch):
    """Every JobSource.fetch_raw returns its fixture; counts calls per source."""
    from app.job_sources import base

    base.clear_cache()
    calls = {}

    async def fake_fetch_raw(self, query, client):
        calls[self.id] = calls.get(self.id, 0) + 1
        return load_fixture(SOURCE_FIXTURES[self.id])

    monkeypatch.setattr(base.JobSource, "fetch_raw", fake_fetch_raw)
    yield calls
    base.clear_cache()
