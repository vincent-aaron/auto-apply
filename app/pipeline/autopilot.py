"""Autopilot: the scheduled pipeline behind both apply modes.

  approve  Each run finds matching jobs and puts them in the approval queue
           (status "queued_for_approval"). Nothing is submitted until the user approves a job;
           approved jobs are then applied to by the engine.
  auto     Each run finds matching jobs and applies to them with no approval step, inside the
           caps (max_per_run, max_per_day). The Pause switch stops everything immediately.

Both modes share the engine's safeguards: its public-internet-only proxy, bot checks that are
never bypassed (that site rests and the run moves on), per-site cooldowns, uploads limited to
the user's résumé and cover letters, and "submitted" only when the site confirms it on screen.

Every engine run goes through app/pipeline/runner.py, which refuses a command that could submit
unless the caller explicitly allows it.
"""

import asyncio
import hashlib
import json
import logging
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional, Tuple

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.engine import cover_letter as engine_cover_letter
from app.engine.form_engine import SUBMIT_UNCONFIRMED
from app.models.application import Application, ApplicationEvent
from app.models.job import Job
from app.models.settings import Settings
from app.models.user import UserProfile
from app.pipeline import runner, scout, store, writer

log = logging.getLogger("autoapply.autopilot")

QUEUE_LIMIT = 10          # jobs added to the approval queue per scan
LINE_UP_FACTOR = 3        # candidates handed to the engine per job wanted (it drops ones it can't fill)
AUTO_LINE_UP_FACTOR = 8
SCHEDULER_PERIOD_SECONDS = 60

Q_STATUS = "queued_for_approval"
# Sources whose postings are on remote-job boards (the engine treats those links as one "remote_board" site)
REMOTE_SOURCES = ("remotive", "jobicy", "himalayas", "remoteok", "weworkremotely", "workingnomads", "companyforms",
                  "hnhiring", "jobspresso", "realworkfromanywhere", "larajobs")
_busy = {"running": False, "what": ""}


# ------------------------------------------------------------------ schedule
def is_due(settings: Settings, now: Optional[datetime] = None) -> bool:
    """True when a scheduled run should start: not paused, and the interval has passed since the last one."""
    if settings.paused:
        return False
    last = settings.last_run_at
    if last is None:
        return True
    hours = ((now or datetime.utcnow()) - last).total_seconds() / 3600
    return hours >= float(settings.auto_interval_hours or store.DEFAULT_INTERVAL_HOURS)


def next_due(settings: Settings, now: Optional[datetime] = None) -> Optional[datetime]:
    """When the next scheduled run starts (None while paused)."""
    if settings.paused:
        return None
    if settings.last_run_at is None:
        return now or datetime.utcnow()
    return settings.last_run_at + timedelta(hours=float(settings.auto_interval_hours or store.DEFAULT_INTERVAL_HOURS))


def today_count(db: Session, user_id: str) -> int:
    """Applications submitted today (UTC day)."""
    start = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    return (db.query(Application).filter(Application.user_id == user_id, Application.status == "submitted",
                                         Application.submitted_at >= start).count())


def budget(db: Session, user: UserProfile, settings: Settings, requested: Optional[int] = None) -> int:
    """How many applications may still go out in this run: the per-run cap, then what is left of today's cap."""
    per_run = int(settings.max_per_run or 5)
    left_today = int(settings.max_per_day or 15) - today_count(db, user.id)
    return max(0, min(int(requested or per_run), per_run, left_today))


def is_busy() -> bool:
    return _busy["running"] or runner.is_running()


def status(db: Session, user: UserProfile, now: Optional[datetime] = None) -> Dict[str, Any]:
    settings = store.get_settings(db, user)
    due = next_due(settings, now)
    return {
        "mode": store.effective_mode(settings), "paused": bool(settings.paused), "running": is_busy(),
        "last_run_at": settings.last_run_at.isoformat() if settings.last_run_at else None,
        "next_run_at": due.isoformat() if due else None,
        "interval_hours": settings.auto_interval_hours, "max_per_run": settings.max_per_run,
        "max_per_day": settings.max_per_day, "submitted_today": today_count(db, user.id),
        "queued": db.query(Application).filter(Application.user_id == user.id, Application.status == Q_STATUS).count(),
    }


# ------------------------------------------------------------------ database helpers
def add_event(db: Session, application: Application, event_type: str, description: str,
              meta: Optional[Dict[str, Any]] = None) -> None:
    db.add(ApplicationEvent(application_id=application.id, event_type=event_type, description=description[:1000],
                            event_metadata=json.dumps(meta) if meta else None))


def _hash(text: str) -> str:
    return hashlib.md5(text.encode("utf-8")).hexdigest()


def job_for(db: Session, data: Dict[str, Any]) -> Job:
    """The Job row for a pipeline job dict (or an engine result), created if new. The same posting on
    another board (same company and title) is not stored twice."""
    url = data.get("url") or ""
    title, company = (data.get("title") or "Job").strip(), (data.get("company") or "").strip()
    existing = db.query(Job).filter(Job.source_url == url).first() if url else None
    if existing is None and company:
        existing = (db.query(Job).filter(func.lower(Job.title) == title.lower(), func.lower(Job.company) == company.lower()).first())
    if existing is not None:
        return existing
    fp = data.get("fingerprint") or f"{company.lower()}|{title.lower()}|{url}"
    job = Job(title=title[:300], company=(company or "Unknown company")[:200], description=data.get("description") or "",
              location=(data.get("location") or "")[:200], is_remote=bool(data.get("remote")) or "remote" in (data.get("location") or "").lower(),
              source=(data.get("source") or "engine")[:50], source_job_id=str(data.get("id") or "")[:100] or None,
              source_url=url or None, source_hash=_hash("fp:" + fp), salary_currency=data.get("salary_currency") or "PHP",
              employment_type=data.get("employment_type"))
    db.add(job)
    db.flush()
    return job


def application_for(db: Session, user: UserProfile, job: Job) -> Application:
    app = db.query(Application).filter(Application.user_id == user.id, Application.job_id == job.id).first()
    if app is None:
        app = Application(user_id=user.id, job_id=job.id, status="discovered")
        db.add(app)
        db.flush()
    return app


def answers_of(app: Application) -> Dict[str, Any]:
    try:
        out = json.loads(app.generated_answers or "{}")
    except ValueError:
        return {}
    return out if isinstance(out, dict) else {}


# ------------------------------------------------------------------ approve mode: scan
async def find_candidates(db: Session, user: UserProfile, settings: Settings,
                          factor: int, limit: int) -> Tuple[List[Tuple[Dict[str, Any], Dict[str, Any]]], Dict[str, str]]:
    """Fetch, rank and return the best `limit * factor` new jobs (jobs this user already has a record of are left out)."""
    prefs = store.build_prefs(settings)
    candidate = store.build_candidate(user, store.latest_resume(db, user.id))
    jobs, source_status = await scout.refresh_sources(prefs)
    seen = {u for (u,) in db.query(Job.source_url).join(Application, Application.job_id == Job.id)
            .filter(Application.user_id == user.id, Job.source_url.isnot(None)).all()}
    ranked = scout.rank(jobs, prefs, candidate, seen_urls=seen)
    return ranked[:max(1, limit) * factor], source_status


async def _draft(job: Dict[str, Any], candidate: Dict[str, Any], prefs: Dict[str, Any], ev: Dict[str, Any],
                 engine_profile: Dict[str, Any]) -> Tuple[Dict[str, Any], str]:
    """Draft answers and a cover letter for the queue. The engine writes its own fact-checked letter when it applies."""
    try:
        prepared = await writer.prepare_answers(job, candidate, prefs, ev)
    except Exception:  # drafting must never stop a scan
        log.exception("drafting answers failed")
        prepared = {"answers": {}, "cover_letter": None}
    letter = prepared.get("cover_letter")
    if not letter:
        letter = engine_cover_letter._finish(engine_cover_letter.template(engine_profile, job), engine_profile, job)
    return prepared.get("answers") or {}, letter


async def scan(db: Session, user: UserProfile, settings: Settings, *, limit: int = QUEUE_LIMIT) -> Dict[str, Any]:
    """Approve mode: find fitting jobs and queue them for approval. Applies to nothing (the engine runs with --recommend)."""
    prefs = store.build_prefs(settings)
    candidate = store.build_candidate(user, store.latest_resume(db, user.id))
    ranked, source_status = await find_candidates(db, user, settings, LINE_UP_FACTOR, limit)
    by_url = {j["url"]: (j, ev) for j, ev in ranked}
    resume = store.latest_resume(db, user.id)
    profile = store.build_engine_profile(user, settings, resume, max_per_run=limit)
    profile["limits"]["max_per_day"] = 10_000        # recommending applies to nothing, so today's cap must not block it
    chosen: List[Dict[str, Any]] = []
    verified = False
    engine_note = ""
    if ranked and profile.get("resume_path"):
        try:
            path = runner.write_profile(profile)
            queue_file = runner.write_queue_file([j["url"] for j, _ in ranked])
            cmd = runner.engine_command(queue_file=queue_file, max_apply=limit, recommend=True)
            rep = await runner.run_and_report(cmd, runner.engine_env(runner.data_dir(), path), allow_submit=False)
            chosen = rep.recommended
            verified = rep.ok or bool(chosen)
            engine_note = rep.tail
        except Exception as e:  # the engine being unavailable must not lose the ranked list
            log.warning("engine --recommend failed: %s", e)
            engine_note = f"{type(e).__name__}: {e}"[:200]
    else:
        engine_note = "no résumé uploaded yet" if ranked else ""
    if not verified:
        chosen = [{"title": j["title"], "company": j.get("company") or "", "location": j.get("location") or "", "url": j["url"]}
                  for j, _ in ranked]
    queued = 0
    for pick in chosen:
        if queued >= limit:
            break
        found = by_url.get(pick.get("url"))
        job_data, ev = found if found else ({**pick}, None)
        job = job_for(db, job_data)
        app = application_for(db, user, job)
        if app.status not in ("discovered", None):
            continue                                  # already queued or handled (submitted, skipped, ...)
        answers, letter = await _draft(job_data, candidate, prefs, ev or {}, profile) if found else ({}, "")
        app.status = Q_STATUS
        app.compatibility_score = float(ev["score"]) if ev else None
        if ev:
            app.matching_explanation = "; ".join((ev.get("pros") or []) + (ev.get("cons") or []))[:2000]
            app.missing_skills = json.dumps(ev.get("missing") or [])
            app.matching_skills = json.dumps(ev.get("components", {}).get("skills", {}).get("matched", []))
        app.generated_answers = json.dumps(answers)
        app.cover_letter = letter or None
        add_event(db, app, "queued", "Queued for your approval" + ("" if verified else " (the engine did not check this page)"),
                  {"score": app.compatibility_score, "verified": verified})
        queued += 1
    db.commit()
    return {"queued": queued, "considered": len(ranked), "verified": verified, "sources": source_status, "engine": engine_note}


# ------------------------------------------------------------------ applying (approved jobs, or auto mode)
STATUS_FROM_ENGINE = {"submitted": "submitted", "needs_answer": "needs_answer"}


def record_rows(db: Session, user: UserProfile, rows: List[Dict[str, str]], known: Optional[Dict[str, Dict[str, Any]]] = None,
                only_urls: Optional[set] = None) -> List[Application]:
    """Write the engine's results into applications and the audit log."""
    known = known or {}
    out: List[Application] = []
    for r in rows:
        url, st = r.get("url") or "", (r.get("status") or "").lower()
        if not url or (only_urls is not None and url not in only_urls):
            continue
        if only_urls is None and st not in ("submitted", "failed", "needs_answer", "needs_login", "blocked"):
            continue                       # filtered / skipped jobs are not applications
        data = {**known.get(url, {}), "url": url, "title": r.get("title") or known.get(url, {}).get("title"),
                "company": r.get("company") or known.get(url, {}).get("company"), "location": r.get("location")}
        job = job_for(db, data)
        app = application_for(db, user, job)
        reason = (r.get("reason") or "")[:900]
        if st == "submitted":
            app.status, app.submitted_at = "submitted", datetime.utcnow()
            add_event(db, app, "submitted", "Submitted by the engine; the site confirmed it on screen. " + reason, {"site": r.get("site")})
        elif st == "needs_answer":
            app.status = "needs_answer"
            add_event(db, app, "needs_answer", "The form asks something only you can answer: " + (r.get("unanswered") or "")[:600])
        else:
            app.status = "failed"
            kind = "submit_unconfirmed" if SUBMIT_UNCONFIRMED in reason else "apply_failed"
            add_event(db, app, kind, f"{st or 'failed'}: {reason}")
        app.notes = reason or app.notes
        out.append(app)
    db.commit()
    return out


async def apply_approved(db: Session, user: UserProfile, settings: Optional[Settings] = None,
                         only: Optional[List[str]] = None) -> Dict[str, Any]:
    """Apply to the jobs the user approved (status "approved"; `only` limits it to those application ids).
    Never touches any other job."""
    settings = settings or store.get_settings(db, user)
    db.refresh(settings)
    if settings.paused:
        return {"ran": False, "reason": "paused"}
    approved = (db.query(Application).filter(Application.user_id == user.id, Application.status == "approved")
                .order_by(Application.updated_at.asc()).all())
    approved = [a for a in approved if a.job and a.job.source_url and (only is None or a.id in only)]
    if not approved:
        return {"ran": False, "reason": "nothing approved"}
    room = budget(db, user, settings, len(approved))
    if room <= 0:
        return {"ran": False, "reason": "daily cap reached"}
    batch = approved[:room]
    profile = store.build_engine_profile(user, settings, store.latest_resume(db, user.id), max_per_run=len(batch))
    missing = store.blockers(profile)
    if missing:
        for a in batch:
            a.status = Q_STATUS
            add_event(db, a, "blocked", "Cannot apply yet. Still needed: " + ", ".join(missing))
        db.commit()
        return {"ran": False, "reason": "missing details", "missing": missing}
    for a in batch:
        a.status = "submitting"
        add_event(db, a, "submitting", "Approved by you; the engine is applying now")
    db.commit()
    urls = [a.job.source_url for a in batch]
    _busy.update(running=True, what="applying")
    try:
        path = runner.write_profile(profile)
        cmd = runner.engine_command(urls=urls, max_apply=len(batch))
        rep = await runner.run_and_report(cmd, runner.engine_env(runner.data_dir(), path), allow_submit=True)
    except Exception as e:
        log.exception("engine run failed")
        for a in batch:
            a.status = "failed"
            add_event(db, a, "apply_failed", f"The engine could not run: {type(e).__name__}: {e}"[:500])
        db.commit()
        return {"ran": True, "error": str(e)}
    finally:
        _busy.update(running=False, what="")
    by_url = {r["url"]: r for r in rep.rows if r.get("url")}
    for a in batch:
        url = a.job.source_url
        if url in by_url:
            record_rows(db, user, [by_url[url]], only_urls={url})
        else:
            a.status = "failed"
            add_event(db, a, "apply_failed", "The engine finished without a result for this job. " + rep.tail)
    db.commit()
    return {"ran": True, "submitted": sum(1 for a in batch if a.status == "submitted"), "total": len(batch), "blocked": rep.blocked}


async def run_auto(db: Session, user: UserProfile, settings: Optional[Settings] = None) -> Dict[str, Any]:
    """Auto mode: find jobs and apply with no approval step, inside the caps. Does nothing unless the mode
    is "auto" and the Pause switch is off (checked again here, right before the engine starts)."""
    settings = settings or store.get_settings(db, user)
    db.refresh(settings)
    if store.effective_mode(settings) != "auto":
        return {"ran": False, "reason": "mode is not auto"}
    if settings.paused:
        return {"ran": False, "reason": "paused"}
    room = budget(db, user, settings)
    if room <= 0:
        return {"ran": False, "reason": "daily cap reached"}
    profile = store.build_engine_profile(user, settings, store.latest_resume(db, user.id), max_per_run=room)
    missing = store.blockers(profile)
    if missing:
        return {"ran": False, "reason": "missing details", "missing": missing}
    ranked, source_status = await find_candidates(db, user, settings, AUTO_LINE_UP_FACTOR, room)
    known = {j["url"]: j for j, _ in ranked}
    db.refresh(settings)
    if settings.paused or store.effective_mode(settings) != "auto":      # changed while the jobs were being fetched
        return {"ran": False, "reason": "paused"}
    _busy.update(running=True, what="auto")
    try:
        path = runner.write_profile(profile)
        queue_file = runner.write_queue_file([j["url"] for j, _ in ranked])
        cmd = runner.engine_command(queue_file=queue_file, max_apply=room)
        rep = await runner.run_and_report(cmd, runner.engine_env(runner.data_dir(), path), allow_submit=True)
    finally:
        _busy.update(running=False, what="")
    apps = record_rows(db, user, rep.rows, known)
    return {"ran": True, "submitted": sum(1 for a in apps if a.status == "submitted"), "recorded": len(apps),
            "blocked": rep.blocked, "login_needed": rep.login_needed, "sources": source_status, "tail": rep.tail}


async def preview(db: Session, application: Application) -> Dict[str, Any]:
    """Dry run for one queued job: the engine fills the form, saves a screenshot and stops before Submit."""
    user = application.user
    settings = store.get_settings(db, user)
    job = application.job
    if not job or not job.source_url:
        return {"status": "unavailable", "message": "This job has no application link."}
    profile = store.build_engine_profile(user, settings, store.latest_resume(db, user.id), max_per_run=1)
    missing = store.blockers(profile)
    if missing:
        return {"status": "unavailable", "message": "Still needed before a preview: " + ", ".join(missing)}
    path = runner.write_profile(profile)
    cmd = runner.engine_command(urls=[job.source_url], max_apply=1, dry_run=True, debug=True)
    _busy.update(running=True, what="preview")
    try:
        rep = await runner.run_and_report(cmd, runner.engine_env(runner.data_dir(), path), allow_submit=False)
    finally:
        _busy.update(running=False, what="")
    row = next((r for r in rep.rows if r.get("url") == job.source_url), None)
    if row is None:
        add_event(db, application, "preview_failed", "Preview produced no result. " + rep.tail)
        db.commit()
        return {"status": "error", "message": rep.tail or "The preview produced no result."}
    import re as _re
    shot = _re.search(r"screenshot: ([^)\s]+)", row.get("reason") or "")
    application.preview_path = shot.group(1) if shot else application.preview_path
    reason = _re.sub(r"\s*\(screenshot:[^)]*\)", "", row.get("reason") or "")
    add_event(db, application, "previewed", f"Dry run ({row.get('status')}): {reason}. Nothing was submitted.")
    db.commit()
    return {"status": row.get("status"), "message": reason, "screenshot": application.preview_path,
            "unanswered": row.get("unanswered") or ""}


# ------------------------------------------------------------------ scheduler
async def run_cycle(db: Session, user: UserProfile, settings: Settings, now: Optional[datetime] = None) -> List[str]:
    """One full cycle for the current mode: apply anything approved, then scan (approve) or apply (auto)."""
    actions: List[str] = []
    if db.query(Application).filter(Application.user_id == user.id, Application.status == "approved").count():
        res = await apply_approved(db, user, settings)
        actions.append(f"apply_approved:{res.get('reason') or 'ran'}")
    settings.last_run_at = now or datetime.utcnow()
    db.commit()
    if store.effective_mode(settings) == "auto":
        res = await run_auto(db, user, settings)
        actions.append(f"run_auto:{res.get('reason') or 'ran'}")
    else:
        res = await scan(db, user, settings)
        actions.append(f"scan:{res.get('queued')}")
    return actions


async def tick(session_factory: Callable[[], Session], now: Optional[datetime] = None) -> List[str]:
    """One scheduler tick (every 60 s). Returns what it did, for logging and tests."""
    if is_busy():
        return []
    actions: List[str] = []
    with session_factory() as db:
        user = store.primary_user(db)
        if user is None:
            return actions
        settings = store.get_settings(db, user)
        if settings.paused:
            return actions
        _busy.update(running=True, what="tick")
        try:
            if is_due(settings, now):
                actions += await run_cycle(db, user, settings, now)
            elif db.query(Application).filter(Application.user_id == user.id, Application.status == "approved").count():
                res = await apply_approved(db, user, settings)       # approved while paused or over the cap earlier
                actions.append(f"apply_approved:{res.get('reason') or 'ran'}")
        except Exception:
            log.exception("scheduled run failed")
            actions.append("error")
        finally:
            _busy.update(running=False, what="")
    return actions


async def scheduler_loop(session_factory: Callable[[], Session], period: float = SCHEDULER_PERIOD_SECONDS) -> None:
    """Runs for as long as the app runs, ticking every minute."""
    while True:
        try:
            await tick(session_factory)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("scheduler tick failed")
        await asyncio.sleep(period)
