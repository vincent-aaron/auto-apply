"""Job sources backed by free public job-board APIs (no scraping)."""

from app.job_sources.base import (  # noqa: F401
    ELIGIBLE, JobSource, SourceError, SourceResult, classify_eligibility, clear_cache,
    matches_query,
)
from app.job_sources.providers import (
    ArbeitnowSource, HimalayasSource, JobicySource, RemotiveSource,
)

# Display order in the UI
SOURCES = {s.id: s for s in (RemotiveSource(), HimalayasSource(), JobicySource(), ArbeitnowSource())}


def get_source(source_id: str):
    return SOURCES.get((source_id or "").strip().lower())


def source_infos():
    return [s.info() for s in SOURCES.values()]
