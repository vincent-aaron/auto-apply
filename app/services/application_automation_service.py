"""Application automation service ("Prepare form").

Opens the application in a VISIBLE browser window, fills what it safely can
(name, email, phone, resume, matching answers) and leaves the window open for
the user to review and submit. It never submits; see app/browser/apply_session.py.
"""

import logging
from typing import Any, Dict, Optional

from app.browser.apply_session import interactive_browser_status, prepare_in_browser

logger = logging.getLogger(__name__)


class ApplicationAutomationService:
    """Thin wrapper kept for the route and for tests to monkeypatch."""

    def status(self) -> Dict[str, Any]:
        return interactive_browser_status()

    async def prepare_application(
        self,
        job_url: str,
        candidate_info: Dict[str, Any],
        generated_answers: Dict[str, str],
        resume_path: Optional[str] = None,
    ) -> Dict[str, Any]:
        try:
            return await prepare_in_browser(job_url, candidate_info, generated_answers or {}, resume_path)
        except Exception as e:  # leave any opened window as-is for the user
            logger.error(f"Application automation error: {e}")
            message = str(e)
            if "Executable doesn't exist" in message or "playwright install" in message.lower():
                message = ("Playwright's browser isn't installed yet. Run once in the project folder: "
                           "`python -m playwright install chromium` (free, ~150MB), then try again.")
            elif "Timeout" in message:
                message = f"The page took too long to load ({message.splitlines()[0]})."
            return {"status": "error", "message": f"Couldn't prepare the application: {message}"}


application_automation_service = ApplicationAutomationService()
