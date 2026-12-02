"""Settings schemas"""

from pydantic import BaseModel, Field, field_validator
from typing import Literal, Optional


class SettingsUpdate(BaseModel):
    """Update settings"""
    target_countries: Optional[str] = None
    allow_remote: Optional[bool] = None
    allow_fresh_graduate: Optional[bool] = None
    minimum_salary: Optional[int] = None
    daily_application_target: Optional[int] = None
    excluded_job_categories: Optional[str] = None
    enabled_sources: Optional[str] = None
    # Apply mode: "approve" (review each job first) or "auto" (scheduled, within the caps)
    apply_mode: Optional[Literal["approve", "auto"]] = None
    auto_interval_hours: Optional[int] = Field(default=None, ge=1, le=168)
    max_per_run: Optional[int] = Field(default=None, ge=1, le=50)
    max_per_day: Optional[int] = Field(default=None, ge=1, le=200)
    paused: Optional[bool] = None
    allow_job_sites: Optional[bool] = None
    search_keywords: Optional[str] = None
    notice_period: Optional[str] = None

    @field_validator("search_keywords", "notice_period")
    @classmethod
    def _trim(cls, v):
        return v.strip()[:300] if isinstance(v, str) else v


class SettingsResponse(BaseModel):
    """Settings response"""
    id: str
    user_id: str
    target_countries: str
    allow_remote: bool
    allow_fresh_graduate: bool
    minimum_salary: int
    daily_application_target: int
    excluded_job_categories: str
    enabled_sources: str
    apply_mode: str = "approve"
    auto_interval_hours: int = 6
    max_per_run: int = 5
    max_per_day: int = 15
    paused: bool = False
    allow_job_sites: bool = False
    search_keywords: str = ""
    notice_period: str = ""

    class Config:
        from_attributes = True
