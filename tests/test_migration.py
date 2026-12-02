"""An older SQLite file (made before the mode settings existed) is upgraded in place on start-up."""

import sqlite3

from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import sessionmaker

from app.database.base import Base
from app.database.database import migrate_schema
from app.models import application, job, resume, search, settings, user  # noqa: F401  (register every table)
from app.models.settings import Settings

OLD_SETTINGS = """CREATE TABLE settings (
    id VARCHAR PRIMARY KEY, user_id VARCHAR NOT NULL UNIQUE, target_countries VARCHAR, allow_remote BOOLEAN,
    allow_fresh_graduate BOOLEAN, min_experience_years FLOAT, max_experience_years FLOAT, minimum_salary INTEGER,
    salary_currency VARCHAR, daily_application_target INTEGER, excluded_job_categories VARCHAR,
    enabled_sources VARCHAR, created_at DATETIME, updated_at DATETIME)"""
OLD_APPLICATIONS = """CREATE TABLE applications (
    id VARCHAR PRIMARY KEY, user_id VARCHAR NOT NULL, job_id VARCHAR NOT NULL, compatibility_score FLOAT,
    matching_skills TEXT, missing_skills TEXT, matching_explanation TEXT, status VARCHAR, generated_answers TEXT,
    submitted_at DATETIME, notes TEXT, created_at DATETIME, updated_at DATETIME)"""


def old_database(path):
    con = sqlite3.connect(path)
    con.execute(OLD_SETTINGS)
    con.execute(OLD_APPLICATIONS)
    con.execute("INSERT INTO settings (id, user_id, target_countries, minimum_salary) VALUES ('s1', 'u1', 'Philippines', 30000)")
    con.execute("INSERT INTO applications (id, user_id, job_id, status) VALUES ('a1', 'u1', 'j1', 'submitted')")
    con.commit()
    con.close()


def test_old_database_gains_the_new_columns_with_safe_defaults(tmp_path):
    path = tmp_path / "old.db"
    old_database(path)
    eng = create_engine(f"sqlite:///{path}")
    Base.metadata.create_all(bind=eng)                    # creates only missing tables, as at every start
    assert "apply_mode" not in {c["name"] for c in inspect(eng).get_columns("settings")}

    added = migrate_schema(eng)
    assert {"settings.apply_mode", "settings.auto_interval_hours", "settings.max_per_run", "settings.max_per_day",
            "settings.paused", "settings.last_run_at", "settings.allow_job_sites", "applications.cover_letter",
            "applications.preview_path"} <= set(added)

    with eng.connect() as conn:
        row = conn.exec_driver_sql("SELECT apply_mode, auto_interval_hours, max_per_run, max_per_day, paused, allow_job_sites, "
                                   "notice_period, minimum_salary FROM settings").one()
        # the existing row keeps its data and starts in the safe mode, not paused, with the default caps
        assert tuple(row) == ("approve", 6, 5, 15, 0, 0, "", 30000)
        assert conn.exec_driver_sql("SELECT status FROM applications").scalar() == "submitted"
    assert migrate_schema(eng) == []                      # idempotent: a second start changes nothing


def test_a_new_database_needs_no_migration(tmp_path):
    eng = create_engine(f"sqlite:///{tmp_path / 'new.db'}")
    Base.metadata.create_all(bind=eng)
    assert migrate_schema(eng) == []


def test_old_row_loads_through_the_orm_after_migration(tmp_path):
    path = tmp_path / "old.db"
    old_database(path)
    eng = create_engine(f"sqlite:///{path}")
    migrate_schema(eng)
    with sessionmaker(bind=eng)() as db:
        s = db.query(Settings).one()
        assert s.apply_mode == "approve" and s.paused is False and s.max_per_day == 15 and s.last_run_at is None
