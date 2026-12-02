"""Database configuration and session management"""

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, Session
from app.config import settings
from app.database.base import Base

# Create database engine
if settings.database_url.startswith("sqlite"):
    # SQLite requires check_same_thread=False
    engine = create_engine(
        settings.database_url,
        connect_args={"check_same_thread": False},
        echo=settings.debug
    )
else:
    engine = create_engine(
        settings.database_url,
        echo=settings.debug
    )

# Create session factory
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def get_db() -> Session:
    """Get database session"""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def migrate_schema(bind) -> list:
    """Add columns that newer models have but an older SQLite file lacks (ALTER TABLE ADD COLUMN).

    create_all() only creates missing tables, so a database made by an earlier version would
    otherwise miss the new settings columns. Returns the "table.column" names it added.
    """
    from sqlalchemy import inspect, text

    added = []
    inspector = inspect(bind)
    existing_tables = set(inspector.get_table_names())
    with bind.begin() as conn:
        for table in Base.metadata.sorted_tables:
            if table.name not in existing_tables:
                continue
            have = {c["name"] for c in inspector.get_columns(table.name)}
            for col in table.columns:
                if col.name in have:
                    continue
                ddl = f'ALTER TABLE "{table.name}" ADD COLUMN "{col.name}" {col.type.compile(bind.dialect)}'
                default = col.default.arg if col.default is not None and col.default.is_scalar else None
                if isinstance(default, bool):
                    ddl += f" DEFAULT {int(default)}"
                elif isinstance(default, (int, float)):
                    ddl += f" DEFAULT {default}"
                elif isinstance(default, str):
                    ddl += " DEFAULT '" + default.replace("'", "''") + "'"
                conn.execute(text(ddl))
                added.append(f"{table.name}.{col.name}")
    return added


def init_db():
    """Initialize database tables"""
    # Import models to register them with Base
    from app.models.user import UserProfile
    from app.models.resume import Resume
    from app.models.job import Job, Skill
    from app.models.application import Application, ApplicationAnswer, ApplicationEvent
    from app.models.settings import Settings as SettingsModel
    from app.models.search import SearchRun
    
    Base.metadata.create_all(bind=engine)
    migrate_schema(engine)
    print("Database initialized successfully!")


if __name__ == "__main__":
    init_db()
