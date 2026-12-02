"""ATS detection, official posting APIs, job-by-link and the never-submit guarantee."""

import re
from pathlib import Path

import httpx
import pytest

from tests.conftest import load_fixture


@pytest.mark.parametrize("url,ats,org,job_id,form_url", [
    ("https://job-boards.greenhouse.io/gitlab/jobs/8771512002", "greenhouse", "gitlab", "8771512002",
     "https://job-boards.greenhouse.io/gitlab/jobs/8771512002"),
    ("https://boards.greenhouse.io/airbnb/jobs/8365363?gh_src=abc", "greenhouse", "airbnb", "8365363",
     "https://boards.greenhouse.io/airbnb/jobs/8365363"),
    ("https://boards.greenhouse.io/embed/job_app?for=gitlab&token=8771512002", "greenhouse", "gitlab",
     "8771512002", "https://boards.greenhouse.io/embed/job_app?for=gitlab&token=8771512002"),
    ("https://careers.airbnb.com/positions/8365363?gh_jid=8365363", "greenhouse", None, "8365363",
     "https://careers.airbnb.com/positions/8365363?gh_jid=8365363"),
    ("https://jobs.lever.co/palantir/6ed76ce8-4156-4b60-b120-403538bd66cd", "lever", "palantir",
     "6ed76ce8-4156-4b60-b120-403538bd66cd",
     "https://jobs.lever.co/palantir/6ed76ce8-4156-4b60-b120-403538bd66cd/apply"),
    ("https://jobs.lever.co/palantir/6ed76ce8-4156-4b60-b120-403538bd66cd/apply", "lever", "palantir",
     "6ed76ce8-4156-4b60-b120-403538bd66cd",
     "https://jobs.lever.co/palantir/6ed76ce8-4156-4b60-b120-403538bd66cd/apply"),
    ("https://jobs.ashbyhq.com/notion/1fc309c8-da20-4ff2-84c7-8b863ece2b0a", "ashby", "notion",
     "1fc309c8-da20-4ff2-84c7-8b863ece2b0a",
     "https://jobs.ashbyhq.com/notion/1fc309c8-da20-4ff2-84c7-8b863ece2b0a/application"),
    ("https://apply.workable.com/acme/j/ABC123DEF/", "workable", "acme", "ABC123DEF",
     "https://apply.workable.com/acme/j/ABC123DEF/apply/"),
])
def test_detect_ats(url, ats, org, job_id, form_url):
    from app.services.ats import detect_ats

    info = detect_ats(url)
    assert info is not None
    assert (info.ats, info.org, info.job_id, info.form_url) == (ats, org, job_id, form_url)


@pytest.mark.parametrize("url", [
    "https://remotive.com/remote-jobs/software-development/backend-engineer-123",
    "https://himalayas.app/companies/acme/jobs/dev",
    "https://www.indeed.com/viewjob?jk=abc",
    "https://jobs.lever.co/palantir",                 # board, not a posting
    "https://boards.greenhouse.io/gitlab",            # board, not a posting
    "not a url", "", None, "javascript:alert(1)",
])
def test_non_ats_urls(url):
    from app.services.ats import detect_ats

    assert detect_ats(url) is None


def _mock_client(routes):
    def handler(request: httpx.Request):
        for prefix, payload in routes.items():
            if str(request.url).startswith(prefix):
                return httpx.Response(200, json=payload)
        return httpx.Response(404, json={})
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_fetch_posting_greenhouse_lever_ashby():
    from app.services.ats import detect_ats, fetch_posting

    async with _mock_client({
        "https://boards-api.greenhouse.io/v1/boards/gitlab/jobs/": load_fixture("greenhouse_job.json"),
        "https://boards-api.greenhouse.io/v1/boards/gitlab": load_fixture("greenhouse_board.json"),
        "https://api.lever.co/v0/postings/palantir/": load_fixture("lever_posting.json"),
        "https://api.ashbyhq.com/posting-api/job-board/notion": load_fixture("ashby_board.json"),
    }) as client:
        gh = await fetch_posting(detect_ats("https://job-boards.greenhouse.io/gitlab/jobs/8771512002"), client)
        assert gh["title"] == "Backend Engineer, GitLab Orbit" and gh["company"] == "GitLab"
        assert gh["is_remote"] is True and "<" not in gh["description"][:100]

        lv = await fetch_posting(detect_ats("https://jobs.lever.co/palantir/6ed76ce8-4156-4b60-b120-403538bd66cd"), client)
        assert lv["title"] == "Administrative Business Partner" and lv["company"] == "Palantir"
        assert lv["location"] == "Singapore, Singapore"

        ab = await fetch_posting(detect_ats("https://jobs.ashbyhq.com/notion/1fc309c8-da20-4ff2-84c7-8b863ece2b0a"), client)
        assert ab["title"].startswith("Software Engineer, AI Connections") and ab["company"] == "Notion"

        # Embedded Greenhouse (company site) has no board token -> no API lookup
        assert await fetch_posting(detect_ats("https://careers.airbnb.com/positions/1?gh_jid=1"), client) is None


def test_add_job_from_link(monkeypatch):
    from tests.test_app import client
    import app.services.ats as ats

    async def fake_fetch(info, client=None):
        return {"title": "Backend Engineer, GitLab Orbit", "company": "GitLab",
                "location": "Remote, Canada; Remote, United States", "is_remote": True,
                "description": "Build things."}

    monkeypatch.setattr(ats, "fetch_posting", fake_fetch)
    r = client.post("/api/jobs/from-link", json={"url": "https://job-boards.greenhouse.io/gitlab/jobs/8771512002"})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["ats"] == "Greenhouse" and body["auto_filled"] is True and body["source"] == "greenhouse"

    # Any other site: never scraped, so title/company are required
    r = client.post("/api/jobs/from-link", json={"url": "https://www.jobstreet.com.ph/job/123"})
    assert r.status_code == 422
    r = client.post("/api/jobs/from-link", json={"url": "https://www.jobstreet.com.ph/job/123",
                                                  "title": "Junior Web Developer", "company": "Acme PH",
                                                  "location": "Makati, Philippines"})
    assert r.status_code == 201
    assert r.json()["source"] == "link" and r.json()["ats"] is None
    listed = client.get("/api/search/jobs").json()["items"]
    assert any(j["title"] == "Junior Web Developer" for j in listed)
    assert client.post("/api/jobs/from-link", json={"url": "ftp://x"}).status_code == 422


# ------------------------------------------------------- never submits ----
AUTOMATION_FILES = ["app/browser/apply_session.py", "app/services/application_automation_service.py"]


def test_automation_code_never_clicks_presses_or_submits():
    root = Path(__file__).resolve().parents[1]
    forbidden = re.compile(r"\.(click|dblclick|tap|press|press_sequentially|type|check|uncheck|"
                           r"select_option|dispatch_event|submit|requestSubmit)\s*\(")
    for rel in AUTOMATION_FILES:
        src = (root / rel).read_text(encoding="utf-8")
        assert not forbidden.search(src), f"{rel} must not click/press/submit"
        assert "keyboard" not in src and "mouse." not in src
        assert "headless=False" in src or rel.endswith("_service.py")


def test_prepare_is_disabled_without_a_display(monkeypatch):
    from tests.test_app import client, TestingSessionLocal
    from app.config import settings
    from app.models.application import Application

    monkeypatch.setattr(settings, "interactive_browser", "off")
    assert client.get("/api/config").json()["prepare"]["available"] is False

    uid = client.post("/api/users/", json={"name": "No Display", "email": "nodisplay@example.com"}).json()["id"]
    job_id = client.post("/api/jobs/", json={"title": "Junior Developer", "company": "X", "description": "d",
                                              "source": "link", "source_url": "https://example.com/job"}).json()["id"]
    client.post(f"/api/matching/score/{uid}/{job_id}")
    with TestingSessionLocal() as db:
        app_id = db.query(Application).filter(Application.job_id == job_id).first().id
    r = client.post(f"/api/applications/{app_id}/prepare")
    assert r.status_code == 200
    assert r.json()["status"] == "unavailable"
    with TestingSessionLocal() as db:
        assert db.query(Application).get(app_id).status == "discovered"


def test_linux_without_display_is_unavailable(monkeypatch):
    import app.browser.apply_session as s

    monkeypatch.setattr(s.sys, "platform", "linux")
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setattr(s.settings, "interactive_browser", "auto")
    status = s.interactive_browser_status()
    assert status["available"] is False and "display" in status["reason"].lower()
    monkeypatch.setenv("DISPLAY", ":0")
    assert s.interactive_browser_status()["available"] is True or s.os.path.exists("/.dockerenv")
