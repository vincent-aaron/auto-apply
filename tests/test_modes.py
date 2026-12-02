"""The two apply modes: approve (human in the loop) and auto (scheduled, capped).

No test starts a process, a browser or a network connection: the engine is replaced by FakeEngine
(tests/conftest.py), which records every command it is asked to run.
"""

import asyncio
from datetime import datetime, timedelta

import pytest

from app.models.application import Application
from app.models.job import Job
from app.models.settings import Settings
from app.pipeline import autopilot, runner, store


def run(coro):
    return asyncio.run(coro)


def can_submit(cmd):
    return runner.can_submit(cmd)


def statuses(env):
    with env.Session() as db:
        return {a.job.source_url: a.status for a in db.query(Application).all()}


def tick(env, **kw):
    return run(autopilot.tick(env.Session, **kw))


# ----------------------------------------------------------------- command builder / guard
def test_engine_command_builder():
    cmd = runner.engine_command(python="py", urls=["https://a.test/1", "https://a.test/2"], max_apply=2)
    assert cmd == ["py", "-m", "app.engine", "apply", "--url", "https://a.test/1", "--url", "https://a.test/2",
                   "--max", "2", "--headless"]
    assert "--dry-run" in runner.engine_command(dry_run=True, debug=True) and "--debug" in runner.engine_command(debug=True)
    assert "--recommend" in runner.engine_command(recommend=True, queue_file="q.json")
    assert runner.engine_command(queue_file="q.json")[-3:-1] == ["--queue-file", "q.json"]
    # headless by default; a visible/off-screen window is only used when asked for
    assert "--headless" in runner.engine_command() and "--background" not in runner.engine_command()
    assert "--background" in runner.engine_command(headless=False, background=True)


def test_which_commands_can_submit():
    assert can_submit(runner.engine_command(urls=["https://a.test/1"]))
    assert can_submit(runner.engine_command(queue_file="q.json", max_apply=3))
    assert not can_submit(runner.engine_command(urls=["https://a.test/1"], dry_run=True))
    assert not can_submit(runner.engine_command(queue_file="q.json", recommend=True))
    assert not can_submit(["python", "-m", "app.engine", "check"])


def test_runner_refuses_a_submitting_command_without_permission(env):
    cmd = runner.engine_command(urls=["https://jobs.lever.co/acme/1"], max_apply=1)
    with pytest.raises(runner.SubmitNotAllowed):
        run(runner.run_engine(cmd, {}))
    assert env.engine.commands == []                     # nothing was started
    run(runner.run_engine(cmd, {}, allow_submit=True))
    run(runner.run_engine(runner.engine_command(recommend=True), {}))
    run(runner.run_engine(runner.engine_command(urls=["https://jobs.lever.co/acme/1"], dry_run=True), {}))
    assert len(env.engine.commands) == 3


def test_engine_env_points_the_engine_at_the_data_folder(tmp_path):
    e = runner.engine_env(tmp_path, tmp_path / "profile.json")
    assert e["AUTOAPPLY_DATA"] == str(tmp_path) and e["AUTOAPPLY_PROFILE_PATH"] == str(tmp_path / "profile.json")
    assert e["AUTOAPPLY_BROWSER_DIR"] == str(tmp_path / "browser")


# ----------------------------------------------------------------- schedule helpers
def test_is_due_and_next_due():
    now = datetime(2026, 12, 1, 12, 0)
    s = Settings(auto_interval_hours=6, paused=False, last_run_at=None)
    assert autopilot.is_due(s, now) and autopilot.next_due(s, now) == now
    s.last_run_at = now - timedelta(hours=5)
    assert not autopilot.is_due(s, now) and autopilot.next_due(s, now) == now + timedelta(hours=1)
    s.last_run_at = now - timedelta(hours=6)
    assert autopilot.is_due(s, now)
    s.paused = True
    assert not autopilot.is_due(s, now) and autopilot.next_due(s, now) is None


# ----------------------------------------------------------------- approve mode
def test_approve_mode_scheduler_only_lists_jobs_and_never_submits(env):
    env.create_user()                                    # default mode is "approve"
    actions = tick(env)
    assert actions == ["scan:3"]
    assert env.engine.commands and all("--recommend" in c for c in env.engine.commands)
    assert not any(can_submit(c) for c in env.engine.commands)
    assert set(statuses(env).values()) == {"queued_for_approval"}
    with env.Session() as db:
        first = db.query(Application).order_by(Application.compatibility_score.desc()).first()
        assert first.compatibility_score and first.cover_letter and first.generated_answers
        assert first.matching_explanation                  # the reasons shown in the queue
        assert db.query(Application).filter(Application.status == "submitted").count() == 0
    assert tick(env) == []                               # not due again until the interval has passed


def test_approve_mode_never_applies_without_approval_even_when_run_repeatedly(env):
    env.create_user()
    for _ in range(3):
        run(autopilot.run_cycle(*_ctx(env)))
    assert not any(can_submit(c) for c in env.engine.commands)
    assert "submitted" not in statuses(env).values()


def _ctx(env):
    db = env.Session()
    user = store.primary_user(db)
    return db, user, store.get_settings(db, user)


def test_only_the_approved_job_is_applied_to(env):
    env.create_user()
    tick(env)
    queued = env.client.get("/api/queue").json()["items"]
    assert len(queued) == 3
    pick, other = queued[0], queued[1]
    r = env.client.post(f"/api/queue/{pick['id']}/approve")
    assert r.status_code == 200 and r.json()["status"] == "submitting"
    submits = [c for c in env.engine.commands if can_submit(c)]
    assert len(submits) == 1
    assert submits[0][submits[0].index("--url") + 1] == pick["url"] and submits[0].count("--url") == 1
    assert "--max" in submits[0] and submits[0][submits[0].index("--max") + 1] == "1"
    got = statuses(env)
    assert got[pick["url"]] == "submitted" and got[other["url"]] == "queued_for_approval"
    with env.Session() as db:
        app = db.query(Application).get(pick["id"])
        assert app.submitted_at is not None
        assert "submitted" in [e.event_type for e in app.events] and "approved" in [e.event_type for e in app.events]


def test_failed_application_is_recorded_not_submitted(env):
    env.create_user()
    tick(env)
    item = env.client.get("/api/queue").json()["items"][0]
    env.engine.outcomes[item["url"]] = ("failed", "clicked Submit but couldn't confirm it went through, so I won't try it again")
    env.client.post(f"/api/queue/{item['id']}/approve")
    assert statuses(env)[item["url"]] == "failed"
    with env.Session() as db:
        assert "submit_unconfirmed" in [e.event_type for e in db.query(Application).get(item["id"]).events]


def test_skipped_jobs_are_never_applied_or_suggested_again(env):
    env.create_user()
    tick(env)
    item = env.client.get("/api/queue").json()["items"][0]
    assert env.client.post(f"/api/queue/{item['id']}/skip").json()["status"] == "skipped"
    assert env.client.post(f"/api/queue/{item['id']}/approve").status_code == 409      # no longer queued
    n = len(env.engine.commands)
    with env.Session() as db:
        user = store.primary_user(db)
        res = run(autopilot.scan(db, user, store.get_settings(db, user)))
    assert res["queued"] == 0                                                          # everything is already known
    assert not any(can_submit(c) for c in env.engine.commands[n:])
    assert statuses(env)[item["url"]] == "skipped"


def test_preview_is_a_dry_run_and_never_submits(env):
    env.create_user()
    tick(env)
    item = env.client.get("/api/queue").json()["items"][0]
    r = env.client.post(f"/api/queue/{item['id']}/preview")
    assert r.status_code == 200 and r.json()["status"] == "dry-run" and r.json()["screenshot"] == "preview.png"
    cmd = env.engine.commands[-1]
    assert "--dry-run" in cmd and "--debug" in cmd and not can_submit(cmd)
    assert statuses(env)[item["url"]] == "queued_for_approval"
    with env.Session() as db:
        app = db.query(Application).get(item["id"])
        assert app.preview_path == "preview.png" and app.submitted_at is None


def test_no_application_without_a_resume_or_details(env):
    uid = env.client.post("/api/users/", json={"name": "No Resume", "email": "nr@example.com"}).json()["id"]
    with env.Session() as db:
        user = store.primary_user(db)
        item = autopilot.application_for(db, user, autopilot.job_for(db, {"url": "https://jobs.lever.co/x/1", "title": "Dev",
                                                                           "company": "X"}))
        item.status = "approved"
        db.commit()
        res = run(autopilot.apply_approved(db, user))
        assert res["reason"] == "missing details" and "an uploaded résumé" in res["missing"]
        assert db.query(Application).get(item.id).status == "queued_for_approval"      # put back, nothing started
    assert not any(can_submit(c) for c in env.engine.commands) and uid


# ----------------------------------------------------------------- auto mode
def test_auto_mode_applies_within_the_per_run_cap(env):
    env.create_user(apply_mode="auto", max_per_run=2)
    assert tick(env) == ["run_auto:ran"]
    cmd = [c for c in env.engine.commands if can_submit(c)]
    assert len(cmd) == 1 and cmd[0][cmd[0].index("--max") + 1] == "2" and "--queue-file" in cmd[0]
    assert "--recommend" not in cmd[0] and "--dry-run" not in cmd[0] and "--headless" in cmd[0]
    got = statuses(env)
    assert list(got.values()).count("submitted") == 2           # the fake engine stops at --max
    with env.Session() as db:
        events = [e.event_type for e in db.query(Application).filter(Application.status == "submitted").first().events]
        assert "submitted" in events


def test_auto_mode_respects_the_daily_cap(env):
    env.create_user(apply_mode="auto", max_per_run=5, max_per_day=3)
    with env.Session() as db:
        user = store.primary_user(db)
        for n in range(2):                                      # two already went out today
            job = autopilot.job_for(db, {"url": f"https://jobs.lever.co/old/{n}", "title": f"Old {n}", "company": f"Old Co {n}"})
            a = autopilot.application_for(db, user, job)
            a.status, a.submitted_at = "submitted", datetime.utcnow()
        db.commit()
    tick(env)
    cmd = [c for c in env.engine.commands if can_submit(c)][0]
    assert cmd[cmd.index("--max") + 1] == "1"                   # 3 per day - 2 already sent = 1 left
    env.engine.commands.clear()
    with env.Session() as db:
        user = store.primary_user(db)
        settings = store.get_settings(db, user)
        settings.last_run_at = None
        db.commit()
        assert autopilot.budget(db, user, settings) == 0
        assert run(autopilot.run_auto(db, user, settings))["reason"] == "daily cap reached"
    assert env.engine.commands == []                            # at the cap: the engine is not even started


def test_auto_mode_does_nothing_while_paused(env):
    uid = env.create_user(apply_mode="auto", paused=True)
    assert tick(env) == []
    assert env.engine.commands == []
    with env.Session() as db:
        user = store.primary_user(db)
        assert run(autopilot.run_auto(db, user))["reason"] == "paused"
    assert env.engine.commands == [] and uid


def test_pause_switch_stops_the_running_engine_and_blocks_runs(env, monkeypatch):
    uid = env.create_user(apply_mode="auto")
    stopped = []
    monkeypatch.setattr(runner, "stop", lambda: stopped.append(True) or True)
    r = env.client.post(f"/api/autopilot/pause?user_id={uid}", json={"paused": True})
    assert r.json() == {"paused": True, "stopped_running_engine": True} and stopped
    assert env.client.get(f"/api/autopilot/status?user_id={uid}").json()["paused"] is True
    assert env.client.post(f"/api/autopilot/run?user_id={uid}").status_code == 409
    assert env.client.post(f"/api/queue/scan?user_id={uid}").status_code == 409
    assert env.engine.commands == []
    r = env.client.post(f"/api/autopilot/pause?user_id={uid}", json={"paused": False})
    assert r.json()["paused"] is False and len(stopped) == 1       # resuming stops nothing


def test_approving_while_paused_waits_until_resumed(env):
    uid = env.create_user()
    tick(env)
    item = env.client.get("/api/queue").json()["items"][0]
    env.client.post(f"/api/autopilot/pause?user_id={uid}", json={"paused": True})
    r = env.client.post(f"/api/queue/{item['id']}/approve")
    assert r.json()["status"] == "approved" and "paused" in r.json()["message"]
    assert not any(can_submit(c) for c in env.engine.commands)
    env.client.post(f"/api/autopilot/pause?user_id={uid}", json={"paused": False})
    assert tick(env) == ["apply_approved:ran"]                      # the scheduler sends it after resuming
    assert statuses(env)[item["url"]] == "submitted"


def test_switching_from_auto_back_to_approve_stops_automatic_applying(env):
    uid = env.create_user(apply_mode="auto", max_per_run=1)
    tick(env)
    assert any(can_submit(c) for c in env.engine.commands)
    env.engine.commands.clear()
    env.client.put(f"/api/settings/{uid}", json={"apply_mode": "approve"})
    with env.Session() as db:
        user = store.primary_user(db)
        assert run(autopilot.run_auto(db, user))["reason"] == "mode is not auto"
    assert env.engine.commands == []


def test_auto_run_records_failures_and_questions_not_as_submitted(env):
    env.create_user(apply_mode="auto", max_per_run=3)
    urls = [j["url"] for j in env.sources.jobs]
    env.engine.outcomes = {urls[0]: ("needs_answer", "needs an answer"), urls[1]: ("blocked", "bot check"), urls[2]: ("filtered", "too senior")}
    tick(env)
    got = statuses(env)
    assert got[urls[0]] == "needs_answer" and got[urls[1]] == "failed" and urls[2] not in got   # filtered jobs aren't applications
    assert "submitted" not in got.values()
