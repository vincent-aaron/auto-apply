"""Job sources: parsing real API payloads (fixtures), eligibility, caching, search route."""

import httpx
import pytest

from tests.conftest import load_fixture


# ---------------------------------------------------------------- parsing ----
def test_remotive_parse_credits_source_and_classifies_location():
    from app.job_sources import get_source

    src = get_source("remotive")
    jobs = src.parse(load_fixture("remotive.json"))
    assert len(jobs) == 16
    for j in jobs:
        assert j["source"] == "remotive"
        assert j["source_url"].startswith("https://remotive.com/")  # link back to Remotive
        assert j["_eligibility"] in {"worldwide", "philippines", "apac", "restricted", "unspecified"}
        assert j["title"] and j["company"]
        assert "<" not in j["description"][:200]  # HTML converted to text
    by_loc = {j["location"]: j["_eligibility"] for j in jobs}
    assert by_loc["Remote · Worldwide"] == "worldwide"
    assert any(e == "restricted" and "USA" in loc for loc, e in by_loc.items())


def test_himalayas_parse_uses_application_link_and_country_list():
    from app.job_sources import get_source

    payload = load_fixture("himalayas_search.json")
    jobs = get_source("himalayas").parse(payload)
    assert len(jobs) == len(payload["jobs"])
    for raw, job in zip(payload["jobs"], jobs):
        assert job["source_url"] == raw["applicationLink"]  # Himalayas: apply via applicationLink
        countries = raw.get("locationRestrictions") or []
        if not countries:
            assert job["_eligibility"] == "worldwide"
        elif "Philippines" in countries:
            assert job["_eligibility"] == "philippines"
            assert "Philippines" in job["location"]
        else:
            assert job["_eligibility"] == "restricted"


def test_jobicy_parse_geo_values():
    from app.job_sources import get_source

    payload = load_fixture("jobicy.json")
    jobs = get_source("jobicy").parse(payload)
    geo = {raw["jobGeo"]: job["_eligibility"] for raw, job in zip(payload["jobs"], jobs)}
    assert geo["Anywhere"] == "worldwide"
    assert geo["Philippines"] == "philippines"
    assert geo["APAC"] == "apac"
    assert all(j["source_url"].startswith("https://jobicy.com/") for j in jobs)


def test_arbeitnow_remote_without_country_is_unspecified():
    from app.job_sources import get_source

    payload = load_fixture("arbeitnow.json")
    jobs = get_source("arbeitnow").parse(payload)
    for raw, job in zip(payload["data"], jobs):
        if not raw["remote"]:
            assert job["_eligibility"] == "restricted"  # on-site in Europe
        assert job["source_url"].startswith("https://www.arbeitnow.com/")
    assert any(j["_eligibility"] == "unspecified" for j in jobs)


@pytest.mark.parametrize("text,expected", [
    ("Worldwide", "worldwide"),
    ("Anywhere", "worldwide"),
    ("Philippines", "philippines"),
    ("APAC,  Hong Kong", "apac"),
    ("LATAM, Europe, USA, Canada, APAC", "apac"),
    ("USA, Canada", "restricted"),
    ("Malaysia", "restricted"),          # "asia" inside a word is not APAC
    ("", "unspecified"),
])
def test_classify_eligibility(text, expected):
    from app.job_sources import classify_eligibility

    assert classify_eligibility(text)[0] == expected


def test_salary_text_parsing_to_monthly():
    from app.job_sources.base import parse_salary_text

    assert parse_salary_text("$60k - $84k") == (5000, 7000, "USD")
    assert parse_salary_text("$40/hour") == (6400, 6400, "USD")
    assert parse_salary_text("Competitive") == (None, None, None)


def test_query_relevance():
    from app.job_sources import matches_query

    job = {"title": "Backend Engineer", "requirements": "python, django", "description": ""}
    assert matches_query(job, "Junior Python Developer")
    assert not matches_query(job, "React Developer")
    assert matches_query(job, "Software Developer")  # generic words -> any dev role
    assert not matches_query({"title": "Account Executive", "requirements": ""}, "Software Developer")


# ------------------------------------------------------- service + caching ----
async def test_search_service_merges_sources_and_caches(offline_job_sources):
    from app.services.job_search_service import job_search_service

    first = await job_search_service.search("Software Developer", ["remotive", "himalayas", "jobicy"])
    assert first["errors"] == []
    assert set(first["per_source"]) == {"remotive", "himalayas", "jobicy"}
    assert first["total"] > 0
    second = await job_search_service.search("Software Developer", ["remotive", "himalayas", "jobicy"])
    assert all(v["cached"] for v in second["per_source"].values())
    # One network call per source despite two searches (rate-limit friendly)
    assert offline_job_sources == {"remotive": 1, "himalayas": 1, "jobicy": 1}


async def test_failing_source_is_reported_not_fatal(monkeypatch):
    from app.job_sources import base, get_source
    from app.services.job_search_service import job_search_service

    original = base.JobSource.fetch_raw

    async def flaky(self, query, client):
        if self.id == "jobicy":
            raise httpx.ConnectError("network down")
        return await original(self, query, client)

    monkeypatch.setattr(base.JobSource, "fetch_raw", flaky)
    out = await job_search_service.search("developer", ["remotive", "jobicy"])
    assert out["per_source"]["jobicy"]["found"] == 0
    assert any(e["source"] == "jobicy" and "network down" in e["message"] for e in out["errors"])
    assert out["per_source"]["remotive"].get("error") is None
    assert get_source("remotive") is not None


# ------------------------------------------------------------ search route ----
def test_search_route_saves_real_listings_and_filters_ineligible():
    from tests.test_app import client, TestingSessionLocal
    from app.models.job import Job

    uid = client.post("/api/users/", json={"name": "Source Tester", "email": "sources@example.com"}).json()["id"]
    resp = client.post("/api/search/jobs", params=[("user_id", uid), ("query", "Software Developer"),
                                                   ("sources", "jobicy"), ("sources", "remotive")])
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["per_source"]["jobicy"]["found"] >= 1
    assert data["jobs_filtered"] >= 1
    with TestingSessionLocal() as db:
        saved = db.query(Job).filter(Job.source.in_(["jobicy", "remotive"])).all()
        assert saved
        for job in saved:
            assert job.source_url.startswith("https://")
            if not job.is_filtered_out:
                assert any(k in job.location for k in ("Worldwide", "Philippines", "APAC"))
    listed = client.get("/api/search/jobs").json()["items"]
    assert all(not j["is_filtered_out"] for j in listed)


def test_config_lists_sources_and_prepare_status():
    from tests.test_app import client

    cfg = client.get("/api/config").json()
    ids = [s["id"] for s in cfg["sources"]]
    assert ids == ["remotive", "himalayas", "jobicy", "arbeitnow"]
    assert all(s["homepage"].startswith("https://") for s in cfg["sources"])
    assert "available" in cfg["prepare"]
    assert "indeed" not in cfg["enabled_sources"]
