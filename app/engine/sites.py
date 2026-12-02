"""Site adapters: build search URLs, collect job links, and open the built-in
apply form (JobStreet "Quick apply", Indeed "Easily apply", Glassdoor "Easy Apply").

Jobs that send you to a company website ("Apply on company site") are skipped:
those forms are different for every company.

Selectors are based on the sites' current markup and use text fallbacks, but
job sites change often. If something stops working, run with --debug and check
the screenshots in agent_data/screenshots.
"""

import asyncio
import logging
import re
from typing import Dict, List, Optional
from urllib.parse import quote_plus, urljoin, urlparse

from playwright.async_api import Page

logger = logging.getLogger(__name__)


GLASSDOOR_PH_ID = 204
MAX_SEARCH_PAGES = 8
BLOCK_TITLE = re.compile(r"just a moment|blocked|access denied|attention required|verify you are human|captcha|security check", re.I)


class SiteBlocked(RuntimeError):
    """The site showed a bot check / block page. The agent does not bypass these."""


CHALLENGE_TEXT = re.compile(r"humans only|verify you are human|verifying you are human|checking your browser|are you a robot|"
                            r"unusual traffic|needs to review the security of your connection", re.I)


async def is_challenge(page: Page) -> bool:
    """A full-page bot check. These don't always say so in the page title (Glassdoor's says "Humans only" in the page)."""
    if "__cf_chl" in page.url or BLOCK_TITLE.search(await page.title()):
        return True
    try:
        return bool(CHALLENGE_TEXT.search((await page.locator("body").inner_text(timeout=3000))[:1500]))
    except Exception:
        return False


async def check_blocked(page: Page, site_name: str) -> None:
    title = await page.title()
    if await is_challenge(page):
        raise SiteBlocked(f"{site_name} showed a bot check ('{title[:40]}'). Not bypassed: try again later, "
                          "make sure you're logged in (app\\login.bat), or skip this site.")


class Site:
    name = ""
    domains: tuple = ()
    login_url = ""
    searchable = True

    def matches(self, url: str) -> bool:
        """The real site or one of its subdomains. "greenhouse.io.example.net" and "greenhouse.io@10.0.0.1" don't count."""
        host = (urlparse(url).hostname or "").lower().rstrip(".")     # lower(): RemoteOK's links say "remoteOK.com"
        for d in self.domains:
            if d.endswith("."):                 # "glassdoor." = glassdoor.com, glassdoor.co.uk...
                if re.search(rf"(^|\.){re.escape(d)}[a-z]{{2,}}(\.[a-z]{{2,}})?$", host):
                    return True
            elif host == d or host.endswith("." + d):
                return True
        return False

    def search_url(self, keywords: str, location: str, remote_only: bool = False) -> str:
        raise NotImplementedError

    async def collect(self, page: Page, keywords: str, location: str, limit: int, remote_only: bool = False, max_pages: int = MAX_SEARCH_PAGES,
                      start_page: int = 1) -> List[str]:
        """Job links from result pages start_page..max_pages (a later run reads on where the last one stopped)."""
        out: List[str] = []
        first = self.search_url(keywords, location, remote_only)
        for number in range(start_page, max_pages + 1):
            url = self.page_url(first, number)
            if url is None:
                break
            await page.goto(url, wait_until="domcontentloaded")
            await asyncio.sleep(3)
            try:
                await check_blocked(page, self.name)
            except SiteBlocked:
                if out:      # keep what the earlier pages found
                    return out
                raise
            before = len(out)
            for href in await self._job_links(page):
                link = self.clean_url(urljoin(page.url, href).split("#")[0])
                if link not in out:
                    out.append(link)
                if len(out) >= limit:
                    return out
            if len(out) == before:      # no new jobs: this was the last page
                break
            await asyncio.sleep(2)
        return out

    def page_url(self, first: str, number: int) -> Optional[str]:
        """The search results' page `number`, or None if the site has no further pages to fetch."""
        return first if number == 1 else None

    async def _job_links(self, page: Page) -> List[str]:
        raise NotImplementedError

    def clean_url(self, url: str) -> str:
        """One job, one URL: tracking parameters would make it look like a new job."""
        return url

    async def job_info(self, page: Page) -> Dict[str, str]:
        title = await _first_text(page, self.title_selectors) or (await page.title())
        company = await _first_text(page, self.company_selectors)
        location = await _first_text(page, self.location_selectors)
        extra = [await _first_text(page, (s,)) for s in self.meta_selectors]
        description = await _first_text(page, self.description_selectors + ("main", "body"))
        return {"title": title.strip()[:150], "company": (company or "").strip()[:100], "url": page.url,
                "location": (location or "").strip()[:150],
                "description": "\n".join(x for x in extra + [description] if x)[:8000]}

    async def open_apply(self, page: Page) -> Optional[str]:
        """Open the built-in apply form. Return None on success or a skip reason."""
        raise NotImplementedError

    title_selectors: tuple = ("h1",)
    company_selectors: tuple = ()
    location_selectors: tuple = ()
    meta_selectors: tuple = ()
    description_selectors: tuple = ()


async def _first_text(page: Page, selectors) -> str:
    for sel in selectors:
        loc = page.locator(sel).first
        try:
            if await loc.count():
                t = (await loc.inner_text(timeout=2000)).strip()
                if t:
                    return t
        except Exception:
            continue
    return ""


POPUP_CLOSE = ("[role=dialog] button[aria-label*='close' i]", "[aria-modal=true] button[aria-label*='close' i]",
               "[class*='modal' i] button[aria-label*='close' i]", "[class*='modal' i] button[class*='close' i]",
               "button[aria-label='Close']", "button[aria-label='Cancel']", "[data-test*='close' i]")


async def dismiss_popups(page: Page) -> int:
    """Ads and promos can cover the page and swallow clicks (Glassdoor's "Recruiter" pop-up did). Never touches a form's fields."""
    closed = 0
    await page.keyboard.press("Escape")
    await asyncio.sleep(0.5)
    for selector in POPUP_CLOSE:
        button = page.locator(selector).first
        try:
            if await button.count() and await button.is_visible():
                await button.click(timeout=2000)
                closed += 1
                await asyncio.sleep(0.5)
        except Exception:
            continue
    return closed


async def _click_apply(page: Page, easy: re.Pattern, external: re.Pattern, selectors=()) -> Optional[str]:
    """Click the site's own apply button; skip if it only links to a company site."""
    await dismiss_popups(page)
    candidates = [page.locator(s).first for s in selectors]
    candidates.append(page.get_by_role("button", name=easy).first)
    candidates.append(page.get_by_role("link", name=easy).first)
    for loc in candidates:
        try:
            if await loc.count() and await loc.is_visible():
                label = re.sub(r"[​-‏⁠﻿­]", "", await loc.inner_text()).strip()
                if external.search(label):
                    return "goes to the company's own site (skipped)"
                if not easy.search(label):
                    continue
                # The form may open in a new tab.
                try:
                    async with page.expect_popup(timeout=8000) as new_tab:     # this job's own tab, even with others open
                        await loc.click()
                    tab = await new_tab.value
                    await tab.wait_for_load_state("domcontentloaded")
                    return tab  # caller switches to it
                except Exception:
                    await page.wait_for_load_state("domcontentloaded")
                    return None
        except Exception:
            continue
    if await page.get_by_text(external).count():
        return "external company-site application (skipped)"
    return "no built-in apply button found"


class JobStreet(Site):
    name = "jobstreet"
    domains = ("jobstreet.com", "jobsdb.com")
    login_url = "https://ph.jobstreet.com/oauth/login"
    title_selectors = ("[data-automation='job-detail-title']", "h1")
    company_selectors = ("[data-automation='advertiser-name']",)
    location_selectors = ("[data-automation='job-detail-location']",)
    meta_selectors = ("[data-automation='job-detail-work-type']", "[data-automation='job-detail-salary']")
    description_selectors = ("[data-automation='jobAdDetails']",)

    def search_url(self, keywords, location, remote_only=False):
        slug = lambda s: re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")
        url = f"https://ph.jobstreet.com/{slug(keywords)}-jobs"
        return url + (f"/in-{slug(location)}" if location else "") + ("/remote" if remote_only else "")

    def page_url(self, first, number):
        return first if number == 1 else f"{first}?page={number}"

    def clean_url(self, url):
        return url.split("?")[0]

    async def _job_links(self, page):
        return await page.eval_on_selector_all(
            "a[data-automation='jobTitle'], a[href*='/job/']",
            "els => els.map(e => e.getAttribute('href')).filter(h => /\\/job\\/\\d+/.test(h))")

    async def open_apply(self, page):
        res = await _click_apply(page, re.compile(r"quick apply", re.I), re.compile(r"^apply$|company site", re.I),
                                 ("a[data-automation='job-detail-apply']",))
        return res


class Indeed(Site):
    name = "indeed"
    domains = ("indeed.com",)
    login_url = "https://secure.indeed.com/account/login"
    title_selectors = ("[data-testid='jobsearch-JobInfoHeader-title']", "h1")
    company_selectors = ("[data-testid='inlineHeader-companyName']", "[data-company-name]")
    location_selectors = ("[data-testid='inlineHeader-companyLocation']", "[data-testid='job-location']")
    meta_selectors = ("#salaryInfoAndJobType",)
    description_selectors = ("#jobDescriptionText",)

    def search_url(self, keywords, location, remote_only=False):
        # sc=0kf:attr(DSQF7); is Indeed's Remote filter (checked 4 Nov 2026).
        return (f"https://ph.indeed.com/jobs?q={quote_plus(keywords)}&l={quote_plus(location or '')}"
                + ("&sc=0kf%3Aattr%28DSQF7%29%3B" if remote_only else ""))

    def page_url(self, first, number):
        return first if number == 1 else f"{first}&start={(number - 1) * 10}"

    async def _job_links(self, page):
        # Only cards marked "Easily apply": the others go to company sites and would
        # cost a page visit (and bot-check risk) just to be skipped.
        jks = await page.eval_on_selector_all(
            "a[data-jk], a.jcs-JobTitle, [data-jk]",
            """els => els.filter(e => /easily apply/i.test((e.closest('.job_seen_beacon, li') || e).innerText || ''))
                .map(e => e.getAttribute('data-jk') || ((e.href || '').match(/jk=([a-z0-9]+)/) || [])[1]).filter(Boolean)""")
        return [f"https://ph.indeed.com/viewjob?jk={jk}" for jk in dict.fromkeys(jks)]

    async def open_apply(self, page):
        return await _click_apply(page, re.compile(r"apply now|easily apply|^apply$", re.I),
                                  re.compile(r"company site", re.I),
                                  ("#indeedApplyButton", "button[id*='indeedApply']"))


class Glassdoor(Site):
    name = "glassdoor"
    domains = ("glassdoor.",)
    login_url = "https://www.glassdoor.com/profile/login_input.htm"
    title_selectors = ("[data-test='job-title']", "h1")
    company_selectors = ("[data-test='employer-name']", "[data-test='employerName']")
    location_selectors = ("[data-test='location']",)
    description_selectors = ("[class*='JobDetails_jobDescription']",)

    def search_url(self, keywords, location, remote_only=False):
        # applicationType=1 limits results to Easy Apply jobs. Glassdoor ignores place
        # names here and needs its own country id in the path.
        slug = re.sub(r"[^a-z0-9]+", "-", keywords.lower()).strip("-")
        place = "philippines"
        start = len(place) + 1
        url = (f"https://www.glassdoor.com/Job/{place}-{slug}-jobs-SRCH_IL.0,{len(place)}_IN{GLASSDOOR_PH_ID}"
               f"_KO{start},{start + len(slug)}.htm?applicationType=1")
        return url + ("&remoteWorkType=1" if remote_only else "")

    async def _job_links(self, page):
        return await page.eval_on_selector_all(
            "a[href*='/job-listing/']", "els => els.map(e => e.getAttribute('href'))")

    def clean_url(self, url):
        return url.split("&")[0]    # keeps ?jl=<job id>, drops the tracking

    async def open_apply(self, page):
        return await _click_apply(page, re.compile(r"easy apply", re.I), re.compile(r"apply on (employer|company) site", re.I),
                                  ("[data-test='easyApply']", "button[data-test*='apply']"))


async def _apply_after_login(page: Page) -> Optional[str]:
    """Sites that need your account: click Apply, or say a login is needed."""
    await dismiss_popups(page)
    if await page.get_by_text(re.compile(r"ID Proof is lower", re.I)).count():
        return "your OnlineJobs ID Proof level is too low for this job (skipped)"
    easy = re.compile(r"^\s*(apply|apply now|apply for this job|apply to this job)\s*$", re.I)
    for button in (page.get_by_role("button", name=easy).first, page.get_by_role("link", name=easy).first):
        if await button.count() and await button.is_visible():
            await button.click()
            await asyncio.sleep(3)
            if re.search(r"/(login|signin|sign-in|users/sign_in|register|signup)", page.url, re.I):
                return "login required"
            return None
    if await page.get_by_role("link", name=re.compile(r"^\s*(log ?in|sign ?in)\s*$", re.I)).count():
        return "login required"
    return "no built-in apply button found"


class OnlineJobs(Site):
    """Remote jobs for Filipinos. Reading is free; applying needs your own account, and uses its daily Apply Points."""
    name = "onlinejobs"
    domains = ("onlinejobs.ph",)
    login_url = "https://www.onlinejobs.ph/login"
    description_selectors = (".job-description", "#job-description", "main",)

    def search_url(self, keywords, location, remote_only=False):
        return f"https://www.onlinejobs.ph/jobseekers/jobsearch?jobkeyword={quote_plus(keywords)}"

    async def _job_links(self, page):
        return await page.eval_on_selector_all("a[href*='/jobseekers/job/']", "els => els.map(e => e.getAttribute('href'))")

    async def open_apply(self, page):
        return await _apply_after_login(page)


class Wellfound(Site):
    """Startup jobs, many remote. Applying needs your own account."""
    name = "wellfound"
    domains = ("wellfound.com",)
    login_url = "https://wellfound.com/login"
    company_selectors = ("a[href*='/company/']",)
    description_selectors = ("[class*='description' i]", "main")

    def search_url(self, keywords, location, remote_only=False):
        return "https://wellfound.com/role/r/" + re.sub(r"[^a-z0-9]+", "-", keywords.lower()).strip("-")

    async def _job_links(self, page):
        links = await page.eval_on_selector_all("a[href*='/jobs/']", "els => els.map(e => e.getAttribute('href'))")
        return [h for h in links if re.search(r"/jobs/\d+", h or "")]

    def clean_url(self, url):
        return url.split("?")[0]

    async def open_apply(self, page):
        # Turned off: its Apply button can lead to the profile editor. Re-enable only after testing with a real form.
        return "applying on Wellfound is turned off for now (skipped)"


FORM_FIELDS = "input[type=email]:visible, input[type=file], input[name*=name i]:visible, input[id*=name i]:visible"
COOKIE_DECLINE = re.compile(r"^\s*(decline all|reject all|decline|reject|only necessary|necessary only|accept only necessary|"
                            r"use necessary cookies only|allow necessary only|continue without accepting)\s*$", re.I)


async def decline_cookies(page: Page) -> bool:
    """A cookie banner can cover the Apply button (Workable's does). Turn the optional cookies down, which also closes it."""
    for button in (page.get_by_role("button", name=COOKIE_DECLINE).first, page.get_by_role("link", name=COOKIE_DECLINE).first):
        try:
            if await button.count() and await button.is_visible():
                await button.click(timeout=3000)
                await asyncio.sleep(0.5)
                return True
        except Exception:
            continue
    return False


class ATS(Site):
    """Application forms companies host on Greenhouse, Lever, Ashby and Workable.
    They need no job-board login, and many overseas remote jobs end up here."""
    name = "company_form"
    domains = ("greenhouse.io", "lever.co", "ashbyhq.com", "workable.com")
    searchable = False
    title_selectors = ("h1", "h2")
    location_selectors = (".job__location", ".location", ".posting-categories .location", "[class*=location i]")
    description_selectors = (".job__description", ".posting-page", "[class*=description i]")

    async def job_info(self, page):
        info = await super().job_info(page)
        if "//jobs.workable.com/" in page.url:
            # Workable's shared job search: the page title is "Title | Company | Jobs by Workable".
            parts = [p.strip() for p in (await page.title()).split("|")]
            info["company"] = info["company"] or (parts[1] if len(parts) >= 3 else "")
            return info
        m = re.search(r"(?:greenhouse\.io|lever\.co)/(?:embed/job_app\?for=)?([^/?#]+)|//([^.]+)\.workable\.com|ashbyhq\.com/([^/?#]+)", page.url)
        slug = next((g for g in (m.groups() if m else ()) if g), "")
        info["company"] = info["company"] or slug.replace("-", " ").title()
        return info

    async def open_apply(self, page):
        await decline_cookies(page)
        if await page.locator(FORM_FIELDS).count():
            return None
        url = page.url.split("?")[0].rstrip("/")
        if "lever.co" in url and not url.endswith("/apply"):
            await page.goto(url + "/apply", wait_until="domcontentloaded")
        elif "ashbyhq.com" in url and not url.endswith("/application"):
            await page.goto(url + "/application", wait_until="domcontentloaded")
        else:
            easy = re.compile(r"^\s*apply( for this job| now| to this job)?\s*$", re.I)
            for loc in (page.get_by_role("button", name=easy).first, page.get_by_role("link", name=easy).first):
                if await loc.count() and await loc.is_visible():
                    await loc.click()
                    break
        await asyncio.sleep(2.5)
        return None if await page.locator(FORM_FIELDS).count() else "no application form found on this page"


_ATS = ATS()


class RemoteBoard(Site):
    """Listings from the free remote-job APIs. These pages only link onward, so
    follow the link and continue if it reaches a form we support."""
    name = "remote_board"
    domains = ("remotive.com", "jobicy.com", "himalayas.app", "remoteok.com", "weworkremotely.com",
               "workingnomads.com", "arbeitnow.com", "themuse.com", "jobspresso.co", "realworkfromanywhere.com", "larajobs.com")
    searchable = False
    company_selectors = ("[class*=company i]",)
    location_selectors = ("[class*=location i]",)

    async def open_apply(self, page):
        """Find where the board's apply button really goes: a plain link, a redirect through the board, or a new tab."""
        await dismiss_popups(page)
        here = urlparse(page.url).netloc
        hrefs = await page.eval_on_selector_all(
            "a[href]", """els => els.filter(e => /\\bapply\\b/i.test(e.innerText || e.getAttribute('aria-label') || '') || /\\/(apply|out|redirect|click)\\b/i.test(e.href))
                                    .map(e => e.href).filter(h => h.startsWith('http'))""")
        direct = next((h for h in hrefs if _ATS.matches(h)), None)
        outside = [h for h in hrefs if urlparse(h).netloc != here]
        landed = direct or (outside[0] if outside else (hrefs[0] if hrefs else None))
        if landed:
            await page.goto(landed, wait_until="domcontentloaded")
        else:
            button = page.get_by_role("button", name=re.compile(r"\bapply\b", re.I)).first
            if not await button.count() or not await button.is_visible():
                return "no apply link found on this board's page"
            try:
                async with page.expect_popup(timeout=6000) as new_tab:
                    await button.click()
                tab = await new_tab.value
                await tab.wait_for_load_state("domcontentloaded")
                landed = tab.url
                await tab.close()
                await page.goto(landed, wait_until="domcontentloaded")
            except Exception:
                return "its apply button didn't lead anywhere I can follow"
        await asyncio.sleep(2)
        await check_blocked(page, self.name)
        if not _ATS.matches(page.url):
            return f"goes to {urlparse(page.url).netloc}, a site I can't fill (skipped)"
        return await _ATS.open_apply(page)


SITES = [JobStreet(), Indeed(), Glassdoor(), OnlineJobs(), Wellfound()]
ALL_SITES = SITES + [_ATS, RemoteBoard()]
BY_NAME = {s.name: s for s in SITES}


def site_for(url: str) -> Optional[Site]:
    return next((s for s in ALL_SITES if s.matches(url)), None)
