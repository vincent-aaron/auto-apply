"""Approval queue and autopilot control routes.

Approve mode never submits anything that is not explicitly approved here:
  POST /api/queue/scan             find jobs and queue them (the engine only lists them)
  GET  /api/queue                  jobs waiting for approval, with score, reasons and drafts
  POST /api/queue/{id}/preview     dry run: fills the form, saves a screenshot, never submits
  POST /api/queue/{id}/approve     the user's go-ahead: the engine applies to this one job
  POST /api/queue/{id}/skip        drop it (it is not suggested again)
Autopilot control (both modes):
  GET  /api/autopilot/status       mode, pause switch, last/next run, today's count
  POST /api/autopilot/pause        the kill switch: stops the running engine right away
  POST /api/autopilot/run          run one cycle now
"""

import json
import logging
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session, sessionmaker

from app.database.database import get_db
from app.engine import config as engine_config
from app.models.application import Application
from app.models.user import UserProfile
from app.pipeline import autopilot, runner, store

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/queue", tags=["approval queue"])
autopilot_router = APIRouter(prefix="/api/autopilot", tags=["autopilot"])


class PauseBody(BaseModel):
    paused: bool


def _user(db: Session, user_id: Optional[str]) -> UserProfile:
    user = store.primary_user(db, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="Create a profile first.")
    return user


def _owned(db: Session, application_id: str) -> Application:
    app = db.query(Application).filter(Application.id == application_id).first()
    if app is None:
        raise HTTPException(status_code=404, detail="Application not found")
    return app


def _item(app: Application) -> dict:
    job = app.job
    try:
        missing = json.loads(app.missing_skills or "[]")
    except ValueError:
        missing = []
    return {
        "id": app.id, "job_id": app.job_id, "status": app.status,
        "title": job.title if job else "", "company": job.company if job else "",
        "location": job.location if job else "", "source": job.source if job else "",
        "url": job.source_url if job else None,
        "score": app.compatibility_score,
        "reasons": [r.strip() for r in (app.matching_explanation or "").split(";") if r.strip()],
        "missing": missing if isinstance(missing, list) else [],
        "cover_letter": app.cover_letter, "answers": autopilot.answers_of(app),
        "has_preview": bool(app.preview_path),
        "queued_at": app.updated_at.isoformat() if app.updated_at else None,
    }


@router.get("")
async def list_queue(user_id: Optional[str] = None, db: Session = Depends(get_db)):
    user = _user(db, user_id)
    rows = (db.query(Application).filter(Application.user_id == user.id, Application.status == autopilot.Q_STATUS)
            .all())
    rows.sort(key=lambda a: -(a.compatibility_score or 0))
    waiting = db.query(Application).filter(Application.user_id == user.id,
                                           Application.status.in_(["approved", "submitting"])).count()
    return {"items": [_item(a) for a in rows], "total": len(rows), "in_progress": waiting,
            "autopilot": autopilot.status(db, user)}


@router.post("/scan")
async def scan_now(user_id: Optional[str] = None, db: Session = Depends(get_db)):
    """"Find jobs": looks for fitting jobs and queues them. Applies to nothing."""
    user = _user(db, user_id)
    settings = store.get_settings(db, user)
    if settings.paused:
        raise HTTPException(status_code=409, detail="Autopilot is paused. Resume it to look for jobs.")
    if autopilot.is_busy():
        raise HTTPException(status_code=409, detail="A run is already in progress. Try again when it finishes.")
    autopilot._busy.update(running=True, what="scan")
    try:
        result = await autopilot.scan(db, user, settings)
    finally:
        autopilot._busy.update(running=False, what="")
    return result


@router.post("/{application_id}/preview")
async def preview(application_id: str, db: Session = Depends(get_db)):
    """Dry run. Fills the form and saves a screenshot. Never clicks Submit."""
    app = _owned(db, application_id)
    if app.status not in (autopilot.Q_STATUS, "ready_for_review", "discovered"):
        raise HTTPException(status_code=409, detail=f"This job is {app.status}; nothing to preview.")
    status = runner.engine_status()
    if not status["available"]:
        return {"status": "unavailable", "message": status["reason"]}
    if autopilot.is_busy():
        raise HTTPException(status_code=409, detail="A run is already in progress. Try again when it finishes.")
    return await autopilot.preview(db, app)


async def _apply_in_background(bind, user_id: str, application_id: str) -> None:
    """Runs after the response is sent: its own session, since the request's is closed by then."""
    try:
        with sessionmaker(bind=bind, autoflush=False)() as db:
            user = db.query(UserProfile).filter(UserProfile.id == user_id).first()
            if user is not None:
                await autopilot.apply_approved(db, user, only=[application_id])
    except Exception:
        logger.exception("applying to an approved job failed")


@router.post("/{application_id}/approve")
async def approve(application_id: str, background: BackgroundTasks, db: Session = Depends(get_db)):
    """The user's go-ahead for THIS job only. The engine then applies to it."""
    app = _owned(db, application_id)
    if app.status != autopilot.Q_STATUS:
        raise HTTPException(status_code=409, detail=f"Only queued jobs can be approved (this one is {app.status}).")
    if not (app.job and app.job.source_url):
        raise HTTPException(status_code=400, detail="This job has no application link.")
    settings = store.get_settings(db, app.user)
    app.status = "approved"
    autopilot.add_event(db, app, "approved", "You approved this application")
    db.commit()
    if settings.paused:
        return {"id": app.id, "status": "approved", "message": "Approved. Autopilot is paused, so it will be sent after you resume."}
    background.add_task(_apply_in_background, db.get_bind(), app.user_id, app.id)
    return {"id": app.id, "status": "submitting", "message": "Approved. The engine is applying now."}


@router.post("/{application_id}/skip")
async def skip(application_id: str, db: Session = Depends(get_db)):
    app = _owned(db, application_id)
    if app.status not in (autopilot.Q_STATUS, "approved"):
        raise HTTPException(status_code=409, detail=f"This job is {app.status}; it can't be skipped.")
    app.status = "skipped"
    autopilot.add_event(db, app, "skipped", "You skipped this job")
    db.commit()
    return {"id": app.id, "status": "skipped"}


@router.get("/{application_id}/preview.png")
async def preview_image(application_id: str, db: Session = Depends(get_db)):
    app = _owned(db, application_id)
    name = Path(app.preview_path or "").name          # a file name only, never a path
    folder = engine_config.SCREENSHOT_DIR.resolve()
    path = (folder / name).resolve() if name else None
    if not path or folder not in path.parents or not path.is_file():
        raise HTTPException(status_code=404, detail="No preview yet")
    return FileResponse(path, media_type="image/png")


# ----------------------------------------------------------------- autopilot control
@autopilot_router.get("/status")
async def autopilot_status(user_id: Optional[str] = None, db: Session = Depends(get_db)):
    user = _user(db, user_id)
    return {**autopilot.status(db, user), "engine": runner.engine_status()}


@autopilot_router.post("/pause")
async def set_pause(body: PauseBody, user_id: Optional[str] = None, db: Session = Depends(get_db)):
    """Kill switch. Pausing also ends the engine run in progress (and its browser) right now."""
    user = _user(db, user_id)
    settings = store.get_settings(db, user)
    settings.paused = bool(body.paused)
    db.commit()
    stopped = runner.stop() if body.paused else False
    return {"paused": settings.paused, "stopped_running_engine": stopped}


async def _cycle_in_background(bind, user_id: str) -> None:
    try:
        with sessionmaker(bind=bind, autoflush=False)() as db:
            user = db.query(UserProfile).filter(UserProfile.id == user_id).first()
            if user is None:
                return
            settings = store.get_settings(db, user)
            if settings.paused:
                return
            autopilot._busy.update(running=True, what="cycle")
            try:
                await autopilot.run_cycle(db, user, settings)
            finally:
                autopilot._busy.update(running=False, what="")
    except Exception:
        logger.exception("manual run failed")


@autopilot_router.post("/run")
async def run_now(background: BackgroundTasks, user_id: Optional[str] = None, db: Session = Depends(get_db)):
    """Run one cycle now: approve mode scans for jobs, auto mode applies within the caps."""
    user = _user(db, user_id)
    settings = store.get_settings(db, user)
    if settings.paused:
        raise HTTPException(status_code=409, detail="Autopilot is paused.")
    if autopilot.is_busy():
        raise HTTPException(status_code=409, detail="A run is already in progress.")
    background.add_task(_cycle_in_background, db.get_bind(), user.id)
    return {"started": True, "mode": store.effective_mode(settings)}
