"""Job search across free public job-board APIs (see app/job_sources)."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

import httpx

from app.job_sources import SOURCES, get_source
from app.job_sources.base import HTTP_TIMEOUT

logger = logging.getLogger(__name__)


class JobSearchService:
    """Queries the enabled sources concurrently and merges their results."""

    @property
    def sources(self):
        return SOURCES

    async def search(
        self,
        query: str,
        sources: List[str],
        filters: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        valid = [s for s in sources if get_source(s)]
        per_source: Dict[str, Dict[str, Any]] = {}
        errors: List[Dict[str, str]] = []
        jobs: List[Dict[str, Any]] = []
        if not valid:
            return {"total": 0, "jobs": [], "sources_searched": [], "per_source": {},
                    "errors": [], "all_failed": False}

        async with httpx.AsyncClient(timeout=HTTP_TIMEOUT, follow_redirects=True) as client:
            outcomes = await asyncio.gather(
                *(get_source(s).search(query, client) for s in valid), return_exceptions=True
            )

        failed = 0
        for sid, out in zip(valid, outcomes):
            if isinstance(out, Exception):
                failed += 1
                logger.warning("Job source %s failed: %s", sid, out)
                errors.append({"source": sid, "message": str(out)})
                per_source[sid] = {"found": 0, "error": str(out)}
                continue
            jobs.extend(out.jobs)
            per_source[sid] = {"found": len(out.jobs), "fetched": out.fetched,
                               "cached": out.cached, "stale": out.stale}
            if out.error:
                errors.append({"source": sid, "message": out.error})

        return {
            "total": len(jobs),
            "jobs": jobs,
            "sources_searched": valid,
            "per_source": per_source,
            "errors": errors,
            "all_failed": failed == len(valid),
            "timestamp": datetime.utcnow().isoformat(),
        }


job_search_service = JobSearchService()
