"""Approval-queue routes and the mode settings. Offline (see tests/conftest.py)."""

from app.models.application import Application
from app.pipeline import store


def scan(env, uid=None):
    q = f"?user_id={uid}" if uid else ""
    return env.client.post(f"/api/queue/scan{q}")


def engine_profile(env):
    with env.Session() as db:
        user = store.primary_user(db)
        return store.build_engine_profile(user, store.get_settings(db, user), store.latest_resume(db, user.id))


def test_queue_is_empty_until_a_scan_and_needs_a_profile(env):
    assert env.client.get("/api/queue").status_code == 404            # no profile yet
    env.create_user()
    body = env.client.get("/api/queue").json()
    assert body["items"] == [] and body["total"] == 0 and body["autopilot"]["mode"] == "approve"


def test_find_jobs_fills_the_queue_best_first_with_reasons_and_drafts(env):
    env.create_user()
    res = scan(env).json()
    assert res["queued"] == 3 and res["verified"] is True
    body = env.client.get("/api/queue").json()
    assert [i["status"] for i in body["items"]] == ["queued_for_approval"] * 3
    scores = [i["score"] for i in body["items"]]
    assert scores == sorted(scores, reverse=True) and all(s >= 50 for s in scores)
    item = body["items"][0]
    assert item["title"] == "Junior Software Developer" and item["url"].startswith("https://jobs.lever.co/")
    assert item["reasons"] and "Dear Hiring Team" in item["cover_letter"] and item["answers"]
    # finding jobs again adds nothing new, and never submits
    assert scan(env).json()["queued"] == 0
    assert not any(env.runner.can_submit(c) for c in env.engine.commands)


def test_scan_falls_back_to_ranked_jobs_when_the_engine_is_unavailable(env, monkeypatch):
    env.create_user()

    async def broken(*a, **k):
        raise OSError("python not found")

    monkeypatch.setattr(env.runner, "_spawn", broken)
    res = scan(env).json()
    assert res["queued"] == 3 and res["verified"] is False and "OSError" in res["engine"]
    with env.Session() as db:
        events = [e.description for a in db.query(Application).all() for e in a.events]
    assert events and all("did not check" in d for d in events)


def test_approve_and_skip_only_work_on_queued_jobs(env):
    env.create_user()
    scan(env)
    a, b, _ = env.client.get("/api/queue").json()["items"]
    assert env.client.post(f"/api/queue/{a['id']}/approve").json()["status"] == "submitting"
    assert env.client.post(f"/api/queue/{a['id']}/approve").status_code == 409     # already sent
    assert env.client.post(f"/api/queue/{a['id']}/skip").status_code == 409
    assert env.client.post(f"/api/queue/{b['id']}/skip").json()["status"] == "skipped"
    assert env.client.post("/api/queue/nope/approve").status_code == 404
    assert env.client.get("/api/queue").json()["total"] == 1


def test_preview_image_is_served_only_from_the_screenshot_folder(env):
    env.create_user()
    scan(env)
    item = env.client.get("/api/queue").json()["items"][0]
    assert env.client.get(f"/api/queue/{item['id']}/preview.png").status_code == 404      # no preview yet
    shots = env.folder / "screenshots"
    shots.mkdir(parents=True, exist_ok=True)
    (shots / "preview.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    env.client.post(f"/api/queue/{item['id']}/preview")
    r = env.client.get(f"/api/queue/{item['id']}/preview.png")
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    # a path in the stored name can never leave the screenshot folder
    with env.Session() as db:
        app = db.query(Application).get(item["id"])
        app.preview_path = "../../secret.txt"
        db.commit()
    (env.folder / "secret.txt").write_text("secret")
    assert env.client.get(f"/api/queue/{item['id']}/preview.png").status_code == 404


def test_preview_unavailable_when_the_engine_cannot_run(env, monkeypatch):
    env.create_user()
    scan(env)
    item = env.client.get("/api/queue").json()["items"][0]
    monkeypatch.setattr(env.runner, "engine_status", lambda: {"available": False, "headless": True, "reason": "no browser"})
    r = env.client.post(f"/api/queue/{item['id']}/preview")
    assert r.json() == {"status": "unavailable", "message": "no browser"}


def test_a_busy_engine_refuses_a_second_run(env):
    env.create_user()
    env.autopilot._busy.update(running=True, what="scan")
    assert scan(env).status_code == 409


def test_status_reports_mode_caps_and_the_next_run(env):
    uid = env.create_user(apply_mode="auto", max_per_run=2, max_per_day=7, auto_interval_hours=3)
    s = env.client.get(f"/api/autopilot/status?user_id={uid}").json()
    assert (s["mode"], s["max_per_run"], s["max_per_day"], s["interval_hours"]) == ("auto", 2, 7, 3)
    assert s["paused"] is False and s["submitted_today"] == 0 and s["engine"]["available"] is True
    assert s["next_run_at"]


def test_run_now_scans_in_approve_mode(env):
    uid = env.create_user()
    r = env.client.post(f"/api/autopilot/run?user_id={uid}")
    assert r.json() == {"started": True, "mode": "approve"}
    assert env.client.get("/api/queue").json()["total"] == 3
    assert not any(env.runner.can_submit(c) for c in env.engine.commands)


# ------------------------------------------------------------------ settings
def test_mode_settings_round_trip_and_validate(env):
    uid = env.create_user()
    s = env.client.get(f"/api/settings/{uid}").json()
    assert (s["apply_mode"], s["auto_interval_hours"], s["max_per_run"], s["max_per_day"], s["paused"]) == ("approve", 6, 5, 15, False)
    r = env.client.put(f"/api/settings/{uid}", json={"apply_mode": "auto", "max_per_run": 1, "max_per_day": 4, "paused": True,
                                                     "auto_interval_hours": 12, "allow_job_sites": True})
    assert r.status_code == 200
    s = env.client.get(f"/api/settings/{uid}").json()
    assert (s["apply_mode"], s["max_per_run"], s["max_per_day"], s["paused"], s["allow_job_sites"]) == ("auto", 1, 4, True, True)
    for bad in ({"apply_mode": "yolo"}, {"max_per_run": 0}, {"max_per_day": 1000}, {"auto_interval_hours": 0}):
        assert env.client.put(f"/api/settings/{uid}", json=bad).status_code == 422


def test_signed_in_sites_are_opt_in_in_the_engine_profile(env):
    uid = env.create_user()
    profile = engine_profile(env)
    assert profile["allow_job_sites"] is False and profile["search"]["sites"] == []
    env.client.put(f"/api/settings/{uid}", json={"allow_job_sites": True})
    profile = engine_profile(env)
    assert profile["allow_job_sites"] is True and profile["search"]["sites"] == ["jobstreet", "indeed", "glassdoor"]
