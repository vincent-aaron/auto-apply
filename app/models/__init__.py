"""Database models. Importing the package registers every table, so relationships resolve in any import order."""

from app.models import application, job, resume, search, settings, user  # noqa: F401
