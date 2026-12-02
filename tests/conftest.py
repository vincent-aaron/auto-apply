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


# ---------------------------------------------------------------------------
# Fixtures for the engine / pipeline tests. Nothing here may reach the network.
# ---------------------------------------------------------------------------
import os  # noqa: E402

from app.engine import free_models as FM  # noqa: E402

# Keys that would make a test call a real AI service if they happen to be set in .env or the shell
AI_KEYS = [p["key"] for p in FM.PROVIDERS if p["key"]] + ["CLOUDFLARE_ACCOUNT_ID", "OPENROUTER_API_KEY"]

# Tests that start a real (headless) browser on local files are opt-in: AUTOAPPLY_BROWSER_TESTS=1
needs_browser = pytest.mark.skipif(os.getenv("AUTOAPPLY_BROWSER_TESTS") != "1",
                                   reason="starts a real headless browser; set AUTOAPPLY_BROWSER_TESTS=1 to run")


@pytest.fixture(autouse=True)
def pretend_sites_count_as_websites(monkeypatch):
    """Engine tests use made-up sites (x.test, a.test, example.com) that don't exist. The browser guard would rightly block
    them, so in tests those reserved names count as public. Real private addresses, localhost and file:// are still blocked."""
    from app.engine import netguard
    real = netguard.host_is_public
    reserved = (".test", ".example", ".invalid", "example.com", "example.org", "example.net")
    monkeypatch.setattr(netguard, "host_is_public",
                        lambda host: True if (host or "").lower().endswith(reserved) or (host or "").lower() in ("x", "a", "b") else real(host))


@pytest.fixture(autouse=True)
def no_real_ai_keys(monkeypatch):
    """No test may call a real AI service: hide every provider key, and turn the keyless provider off."""
    monkeypatch.setenv("AUTOAPPLY_KEYLESS_AI", "false")        # one provider needs no key at all
    for key in AI_KEYS:
        monkeypatch.delenv(key, raising=False)
    from app.engine import llm
    monkeypatch.setattr(llm, "_env", lambda: {"AUTOAPPLY_KEYLESS_AI": "false"})   # ignore the repo's .env too
    from app.config import settings
    from app.services.ai_service import ai_service
    monkeypatch.setattr(settings, "openrouter_api_key", None)                      # a key in .env must not reach a test
    monkeypatch.setattr(ai_service, "api_key", None)


@pytest.fixture(autouse=True)
def isolated_engine_data(tmp_path, monkeypatch):
    """The engine's profile, answers, log and screenshots go to a temp folder, never to the repo's data/."""
    from app.engine import config as engine_config
    folder = tmp_path / "engine-data"
    for name, value in (("DATA_DIR", folder), ("PROFILE_PATH", folder / "profile.json"), ("ANSWERS_PATH", folder / "answers.json"),
                        ("LOG_PATH", folder / "applications.csv"), ("SCREENSHOT_DIR", folder / "screenshots"),
                        ("STATE_PATH", folder / "state.json"), ("BROWSER_PROFILE_DIR", folder / "browser")):
        monkeypatch.setattr(engine_config, name, value)
    yield folder


# ---------------------------------------------------------------------------
# A private database and a fake engine for the mode / queue tests
# ---------------------------------------------------------------------------
import csv  # noqa: E402
import json  # noqa: E402
from datetime import datetime  # noqa: E402
from types import SimpleNamespace  # noqa: E402

LOG_FIELDS = ["time", "site", "status", "title", "company", "url", "reason", "unanswered", "setup", "location"]


def make_job(n: int, title: str = "Junior Software Developer", company: str = None) -> dict:
    """A job as the sources produce it (see app/sourcing/base.py), written to fit the default test profile."""
    from app.sourcing.base import Source
    return Source.job("remotive", n, title=title, company=company or f"Acme {n}", location="Worldwide", remote=1,
                      employment_type="Full-time", level="", url=f"https://jobs.lever.co/acme{n}/{n}", tags=["python"], posted_at="",
                      description="We need a junior developer. Python, FastAPI and SQL. Entry level welcome. Fully remote, open worldwide.")


class FakeEngine:
    """Stands in for runner._spawn: records every command, starts nothing, and writes the CSV rows a real run would.

    outcomes maps a job URL to ("submitted" | "failed" | ..., reason); anything else is submitted."""

    def __init__(self, folder):
        self.folder = folder
        self.commands = []
        self.outcomes = {}
        self.titles = {}
        self.companies = {}

    def urls_of(self, command):
        urls = [command[i + 1] for i, c in enumerate(command) if c == "--url"]
        if "--queue-file" in command:
            urls += json.loads(open(command[command.index("--queue-file") + 1], encoding="utf-8").read())
        return urls

    async def __call__(self, command, env, timeout_minutes):
        from app.pipeline.runner import EngineRun
        self.commands.append(list(command))
        limit = int(command[command.index("--max") + 1]) if "--max" in command else 99
        urls = self.urls_of(command)[:limit]
        out = []
        if "--recommend" in command:
            for u in urls:
                out.append("RECOMMEND " + json.dumps({"title": self.titles.get(u, "Job"), "company": self.companies.get(u, "Acme"), "location": "Remote", "url": u}))
            return EngineRun(output="\n".join(out), returncode=0, command=command)
        self.folder.mkdir(parents=True, exist_ok=True)
        path = self.folder / "applications.csv"
        new = not path.exists()
        with open(path, "a", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=LOG_FIELDS)
            if new:
                w.writeheader()
            for u in urls:
                status, reason = self.outcomes.get(u, ("submitted", "confirmation page shown"))
                if "--dry-run" in command and status == "submitted":
                    status, reason = "dry-run", "form filled (screenshot: preview.png)"
                w.writerow({"time": datetime.now().isoformat(timespec="seconds"), "site": "lever", "status": status,
                            "title": self.titles.get(u, "Job"), "company": self.companies.get(u, "Acme"), "url": u, "reason": reason,
                            "unanswered": "", "setup": "Remote", "location": "Remote"})
        return EngineRun(output="SITE-STATUS " + json.dumps({"blocked": []}), returncode=0, command=command)


@pytest.fixture
def env(monkeypatch, tmp_path, isolated_engine_data):
    """An empty private database behind the real app, a fake engine, and canned job sources. Offline."""
    from fastapi.testclient import TestClient
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool

    from app.database.base import Base
    from app.database.database import get_db
    from app.main import app
    from app.pipeline import autopilot, runner, scout

    from app.models import application, job, resume, search, settings, user  # noqa: F401  (register every table)
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(eng)
    Session = sessionmaker(bind=eng, autoflush=False)

    def override():
        db = Session()
        try:
            yield db
        finally:
            db.close()

    previous = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = override

    fake = FakeEngine(isolated_engine_data)
    monkeypatch.setattr(runner, "_spawn", fake)
    monkeypatch.setattr(runner, "_lock", None)
    monkeypatch.setattr(runner, "engine_status", lambda: {"available": True, "headless": True, "reason": ""})
    jobs = [make_job(1), make_job(2), make_job(3)]
    fake.titles = {j["url"]: j["title"] for j in jobs}
    fake.companies = {j["url"]: j["company"] for j in jobs}
    sources = SimpleNamespace(jobs=jobs)

    async def fake_refresh(prefs, query=None, force=False):
        return list(sources.jobs), {"remotive": "ok"}

    monkeypatch.setattr(scout, "refresh_sources", fake_refresh)
    monkeypatch.setattr(autopilot, "_busy", {"running": False, "what": ""})

    resume_file = tmp_path / "resume.pdf"
    resume_file.write_bytes(b"%PDF-1.4 test resume")
    client = TestClient(app)

    def create_user(**settings):
        """A profile with a résumé and the details applications need; settings override the defaults."""
        from app.models.resume import Resume
        uid = client.post("/api/users/", json={"name": "Ana Reyes", "email": "ana@example.com", "phone": "+639171234567",
                                               "location": "Manila"}).json()["id"]
        with Session() as db:
            db.add(Resume(user_id=uid, filename="resume.pdf", file_path=str(resume_file), file_type="pdf",
                          raw_text="python fastapi sql", skills=json.dumps(["python", "fastapi", "sql"])))
            db.commit()
        body = {"notice_period": "Immediately", "minimum_salary": 25000, "enabled_sources": "remotive"}
        body.update(settings)
        assert client.put(f"/api/settings/{uid}", json=body).status_code == 200
        return uid

    yield SimpleNamespace(client=client, Session=Session, engine=fake, sources=sources, create_user=create_user,
                          folder=isolated_engine_data, autopilot=autopilot, runner=runner)
    if previous is not None:
        app.dependency_overrides[get_db] = previous
    else:
        app.dependency_overrides.pop(get_db, None)
