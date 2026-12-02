"""Pipeline pieces: profile building, scouting/ranking, engine output parsing, saved answers. Offline."""

import asyncio
import json

from app.models.settings import Settings
from app.pipeline import runner, scout, store
from app.pipeline.evaluator import evaluate
from tests.conftest import make_job


def settings_row(**kw):
    base = dict(user_id="u", target_countries="Philippines", allow_remote=True, minimum_salary=25000, salary_currency="PHP",
                excluded_job_categories="BPO,Call Center,Sales", enabled_sources="remotive,jobicy",
                search_keywords="Software Developer,Web Developer", apply_mode="approve", max_per_run=5, max_per_day=15,
                allow_job_sites=False, notice_period="Immediately")
    base.update(kw)
    return Settings(**base)


# ----------------------------------------------------------- preferences become the job spec
def test_settings_become_prefs_and_the_engine_job_spec():
    prefs = store.build_prefs(settings_row())
    assert prefs["positions"] == ["Software Developer", "Web Developer"]
    assert prefs["sources"] == ["remotive", "jobicy", "companyforms"]        # company job lists are always searched
    assert prefs["salary"]["min"] == 25000 and prefs["exclude"]["positions"] == ["BPO", "Call Center", "Sales"]
    spec = store.spec_from_prefs(prefs, False)
    assert spec["keywords"] == ["Software Developer", "Web Developer"] and spec["sites"] == []
    assert spec["home_country"] == "Philippines" and spec["min_salary_monthly"] == 25000
    assert "Remote" in spec["work_setup"] and spec["location"] == ""           # remote jobs aren't tied to a town
    assert "Remote" not in store.build_prefs(settings_row(allow_remote=False))["work_setup"]


def test_engine_profile_has_contact_details_caps_and_blockers(env):
    env.create_user(max_per_run=3, max_per_day=8)
    with env.Session() as db:
        user = store.primary_user(db)
        profile = store.build_engine_profile(user, store.get_settings(db, user), store.latest_resume(db, user.id))
        assert (profile["first_name"], profile["last_name"], profile["email"]) == ("Ana", "Reyes", "ana@example.com")
        assert profile["resume_path"].endswith("resume.pdf") and profile["skills"] == ["python", "fastapi", "sql"]
        assert profile["limits"]["max_per_run"] == 3 and profile["limits"]["max_per_day"] == 8
        assert store.blockers(profile) == []
        # a per-run request never exceeds the daily cap
        assert store.build_engine_profile(user, store.get_settings(db, user), None, max_per_run=50)["limits"]["max_per_run"] == 8
        empty = store.build_engine_profile(user, settings_row(minimum_salary=None, notice_period=""), None)
        assert set(store.blockers(empty)) == {"an uploaded résumé", "a minimum monthly salary (Settings)",
                                              "when you can start (Settings, notice period)"}


def test_profile_file_is_written_into_the_data_folder(env, isolated_engine_data):
    path = runner.write_profile({"first_name": "Ana"})
    assert path == isolated_engine_data / "profile.json" and json.loads(path.read_text(encoding="utf-8")) == {"first_name": "Ana"}


# ----------------------------------------------------------- scouting
def test_rank_scores_filters_and_orders_jobs():
    prefs = store.build_prefs(settings_row())
    cand = {"name": "Ana", "skills": ["python", "fastapi", "sql"], "resume_text": "python fastapi sql", "education": [], "experience": []}
    good = make_job(1)
    senior = make_job(2, title="Senior Staff Software Developer")
    sales = make_job(3, title="Sales Manager")
    ranked = scout.rank([sales, senior, good], prefs, cand)
    assert [j["id"] for j, _ in ranked] == [good["id"]]
    assert ranked[0][1]["score"] >= 50 and ranked[0][1]["pros"]
    assert scout.rank([good], prefs, cand, seen_urls={good["url"]}) == []            # already handled
    old = {**good, "posted_at": "2020-01-01T00:00:00Z"}
    assert scout.rank([old], prefs, cand) == []                                        # too old to apply to
    assert evaluate(good, prefs, cand)["recommended"] is True


def test_refresh_sources_merges_caches_and_survives_a_broken_source(monkeypatch):
    from app import sourcing
    from app.sourcing.base import Source
    calls = []

    class Good(Source):
        name, min_refresh_hours = "good", 3.0

        async def fetch(self, client, query, country=""):
            calls.append(query)
            return [make_job(1), make_job(2, title="Other Job")]

    class Down(Source):
        name = "down"

        async def fetch(self, client, query, country=""):
            raise RuntimeError("503")

    class Twin(Source):
        name = "twin"

        async def fetch(self, client, query, country=""):
            return [make_job(1)]                         # the same posting on another board

    monkeypatch.setitem(sourcing.SOURCES, "good", Good())
    monkeypatch.setitem(sourcing.SOURCES, "down", Down())
    monkeypatch.setitem(sourcing.SOURCES, "twin", Twin())
    monkeypatch.setattr("app.pipeline.scout.SOURCES", sourcing.SOURCES)
    scout.clear_cache()
    prefs = {"positions": ["Developer"], "locations": [{"country": "Philippines"}], "sources": ["good", "down", "twin"]}
    jobs, status = asyncio.run(scout.refresh_sources(prefs))
    assert len(jobs) == 2 and status["down"].startswith("error") and status["good"] == "ok"      # duplicates are kept once
    asyncio.run(scout.refresh_sources(prefs))
    assert calls == ["Developer"]                        # the second call came from the cache, not the provider
    scout.clear_cache()


# ----------------------------------------------------------- engine output and saved answers
def test_engine_output_is_parsed():
    text = "\n".join([
        "[1/2] lever: Dev - Acme", 'RECOMMEND {"title": "Dev", "company": "Acme", "location": "Remote", "url": "https://jobs.lever.co/a/1"}',
        "LOGIN-NEEDED indeed", 'SITE-STATUS {"blocked": ["jobstreet"]}'])
    rep = runner.parse_output(text)
    assert rep.recommended == [{"title": "Dev", "company": "Acme", "location": "Remote", "url": "https://jobs.lever.co/a/1"}]
    assert rep.blocked == ["jobstreet"] and rep.login_needed == ["indeed"] and rep.tail.startswith("SITE-STATUS")


def test_engine_log_rows_are_read_since_a_time(isolated_engine_data):
    isolated_engine_data.mkdir(parents=True, exist_ok=True)
    (isolated_engine_data / "applications.csv").write_text(
        "time,site,status,title,company,url,reason,unanswered,setup,location\n"
        "2026-12-01T10:00:00,lever,submitted,Old,Acme,https://x.test/1,ok,,Remote,\n"
        "2026-12-01T12:00:00,lever,failed,New,Acme,https://x.test/2,nope,,Remote,\n", encoding="utf-8")
    assert [r["title"] for r in runner.read_log("2026-12-01T11:00:00")] == ["New"]
    assert runner.read_log("2027-01-01T00:00:00") == []


def test_saved_answers_never_become_file_uploads(isolated_engine_data):
    saved = runner.share_answers({"Do you hold a visa?": "No", "Upload your id": r"C:\Users\me\id.pdf",
                                  "Secrets": "../../.env", "Long": "x" * 2000, "Years of Python?": 2})
    assert saved == 2
    data = json.loads((isolated_engine_data / "answers.json").read_text(encoding="utf-8"))
    assert data["do you hold a visa"] == "No" and data["years of python"] == 2
    assert not any("id" == k or "secrets" in k for k in data) and data["_sources"]["do you hold a visa"] == "user"


def test_uploads_are_limited_to_the_resume_and_cover_letters(tmp_path, isolated_engine_data):
    from app.engine import config
    resume = tmp_path / "resume.pdf"
    resume.write_bytes(b"%PDF")
    secret = tmp_path / ".env"
    secret.write_text("KEY=1")
    letters = isolated_engine_data / "cover_letters"
    letters.mkdir(parents=True)
    letter = letters / "20261201_acme.docx"
    letter.write_bytes(b"PK")
    profile = {"resume_path": str(resume)}
    assert config.allowed_upload(resume, profile) and config.allowed_upload(letter, profile)
    assert not config.allowed_upload(secret, profile) and not config.allowed_upload(tmp_path / "missing.pdf", profile)
    assert not config.allowed_upload(isolated_engine_data / "profile.json", profile)


# ----------------------------------------------------------- AI fallback and the page
def test_ai_service_falls_back_to_the_engines_free_provider_chain(monkeypatch):
    from app.engine import llm
    from app.services.ai_service import AIService

    calls = []

    async def fake_complete(prompt, temperature=0.3, max_tokens=900, only=None):
        calls.append(prompt)
        return json.dumps({"answers": {"Why us?": "Because the role fits my Python skills."}})

    monkeypatch.setattr(llm, "configured", lambda: ["gemini"])
    monkeypatch.setattr(llm, "complete", fake_complete)
    svc = AIService(api_key=None)
    assert svc.is_configured is True
    out = asyncio.run(svc.generate_application_answers({"name": "Ana"}, {"title": "Dev", "company": "X", "description": "d"}, ["Why us?"]))
    assert out == {"Why us?": "Because the role fits my Python skills."} and len(calls) == 1


def test_ai_service_stays_offline_when_no_provider_has_a_key():
    from app.services.ai_service import AIService
    assert AIService(api_key=None).is_configured is False


def test_page_has_the_approval_queue_and_mode_settings(env):
    html = env.client.get("/").text
    assert 'id="view-queue"' in html and 'name="applyMode"' in html and 'id="btnPause"' in html and "must NOT" not in html
    js = env.client.get("/static/script.js").text
    for route in ("/api/queue/scan", "/api/autopilot/pause", "/api/queue/${id}/${act}", "/api/queue?user_id="):
        assert route in js
