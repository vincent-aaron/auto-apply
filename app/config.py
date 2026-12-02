"""Application configuration"""

from pydantic_settings import BaseSettings, SettingsConfigDict
from typing import Optional


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""

    model_config = SettingsConfigDict(env_file=".env", case_sensitive=False, extra="ignore")

    # Database
    database_url: str = "sqlite:///./job_auto_apply.db"

    # OpenRouter AI (uses FREE models by default - see API_KEYS.md)
    openrouter_api_key: Optional[str] = None
    openrouter_model: str = "google/gemma-4-31b-it:free"
    # Or set OPENROUTER_MODEL to "openrouter/free" (auto-routes to a free model)
    # Tried in order when the main model is rate-limited (free models often return 429)
    openrouter_fallback_models: str = "openai/gpt-oss-20b:free,openrouter/free"
    ai_max_retries: int = 2
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    openrouter_site_url: Optional[str] = None   # Optional: your site URL (for rankings)
    openrouter_app_title: Optional[str] = None  # Optional: your app name (for rankings)
    ai_request_timeout_seconds: int = 60

    # Application
    debug: bool = False
    secret_key: str = "your-secret-key-here-change-in-production"

    # Job Search Defaults
    daily_application_target: int = 50
    minimum_salary_php: int = 25000
    country: str = "Philippines"
    allow_remote: bool = True
    allow_fresh_graduate: bool = True

    # Browser automation for "Prepare form".
    # "auto": open a VISIBLE browser when a display is available (Windows/macOS, or Linux
    #         with DISPLAY/WAYLAND_DISPLAY); disabled in headless servers / Docker.
    # "off":  never open a browser (the Prepare button is disabled with an explanation).
    interactive_browser: str = "auto"
    browser_timeout_seconds: int = 30

    # Job sources: free public job-board APIs (no scraping). See README "Job sources".
    enable_remotive: bool = True
    enable_himalayas: bool = True
    enable_jobicy: bool = True
    enable_arbeitnow: bool = False  # mostly Europe-based roles

    # Excluded Categories
    excluded_categories: str = "BPO,Call Center,Customer Service,Sales,Marketing,Network Technician"

    @property
    def excluded_categories_list(self) -> list[str]:
        """Return excluded categories as a list."""
        return [cat.strip() for cat in self.excluded_categories.split(",") if cat.strip()]

    @property
    def enabled_sources(self) -> list[str]:
        """Return list of enabled job sources."""
        flags = {
            "remotive": self.enable_remotive,
            "himalayas": self.enable_himalayas,
            "jobicy": self.enable_jobicy,
            "arbeitnow": self.enable_arbeitnow,
        }
        return [name for name, on in flags.items() if on]

    @property
    def available_sources(self) -> list[str]:
        """Every supported source (enabled or not), in display order."""
        return ["remotive", "himalayas", "jobicy", "arbeitnow"]

    @property
    def openrouter_fallback_models_list(self) -> list[str]:
        """Return fallback models as a list."""
        return [m.strip() for m in self.openrouter_fallback_models.split(",") if m.strip()]

    @property
    def ai_enabled(self) -> bool:
        """Whether an OpenRouter API key is configured."""
        return bool(self.openrouter_api_key and self.openrouter_api_key.strip())


settings = Settings()