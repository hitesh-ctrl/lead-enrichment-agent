"""The agent loop: browse, extract, look for gaps, browse again, then search the web."""
from __future__ import annotations

import logging
import re
import time
from urllib.parse import urlsplit

from .browser import BrowserSession, FetchedPage
from .cleaner import build_context, estimate_tokens
from .config import Settings
from .contacts import (clean_linkedin, find_emails, find_linkedin, fold, linkedin_key, name_matches_profile)
from .discovery import candidates, canonical, email_pages, guessed_pages, normalize_domain, pick_pages, same_site
from .llm import LLMClient, LLMError
from .models import CompanyProfile, ContactPoint, Leader, LLMExtraction

log = logging.getLogger(__name__)
FOLLOW_UP_PAGES = 3
MAX_SEARCHED_LEADERS = 3
MAX_PROFILE_LOOKUPS = 2
MAX_EMAIL_PAGES = 2
FOUNDER = re.compile(r"founder|\bceo\b|chief executive", re.I)


class LeadAgent:
    def __init__(self, settings: Settings, browser: BrowserSession, llm: LLMClient) -> None:
        self.settings = settings
        self.browser = browser
        self.llm = llm
        self._outsiders: set[str] = set()  # people identified as customers, investors, ...

    async def enrich(self, raw_domain: str) -> CompanyProfile:
        """Enrich one domain. Always returns a profile, whatever goes wrong."""
        started = time.monotonic()
        profile = CompanyProfile(domain=raw_domain)
        try:
            profile.domain = normalize_domain(raw_domain)
            self._outsiders.clear()
            log.info("%s", profile.domain)
            await self._run(profile)
        except Exception as exc:  # last line of defence: one site must never stop the batch
            log.exception("  unexpected failure for %s", raw_domain)
            profile.errors.append(f"{type(exc).__name__}: {exc}")
        profile.status = final_status(profile)
        profile.duration_seconds = round(time.monotonic() - started, 1)
        return profile

    async def _run(self, profile: CompanyProfile) -> None:
        home = await self._fetch_home(profile)
        if home is None:
            profile.errors.append("homepage could not be loaded")
            return
        # Follow rebrands and redirects: crawl the site that the domain really points to.
        site = (urlsplit(home.record.url).hostname or profile.domain).removeprefix("www.")
        visited = {canonical(home.record.url)}
        ranked = candidates(home.links, site, visited)
        reserve = FOLLOW_UP_PAGES if self.settings.max_pages > 3 else 0
        first_round = max(self.settings.max_pages - 1 - reserve, 0)
        targets = pick_pages(ranked, first_round) or guessed_pages(home.record.url)[:first_round]
        pages = [home] + await self._visit(profile, site, targets, visited)

        extraction = await self._extract(profile, site, pages)
        missing = find_gaps(profile)
        budget = self.settings.max_pages - len(visited)
        if extraction and missing and budget > 0:
            links = [link for page in pages for link in page.links]
            remaining = dict(list(candidates(links, site, visited).items())[:40])
            chosen = await self._plan(profile, missing, remaining, min(budget, FOLLOW_UP_PAGES))
            extra = await self._visit(profile, site, chosen, visited)
            if extra:
                # Follow-up pages go first after the homepage so they get a full share of the token budget.
                extraction = await self._extract(profile, site, [home, *extra, *pages[1:]]) or extraction

        if not profile.contact_points:  # needs no LLM call, so it may go past the page budget
            links = [link for page in pages for link in page.links]
            targets = email_pages(candidates(links, site, visited), MAX_EMAIL_PAGES)
            profile.contact_points = collect_emails(await self._visit(profile, site, targets, visited), site)
        if self.settings.use_search and extraction:
            await self._search_people(profile)
        profile.confidence_score = confidence(profile, extraction.confidence if extraction else None)

    async def _fetch_home(self, profile: CompanyProfile) -> FetchedPage | None:
        for url in (f"https://{profile.domain}/", f"https://www.{profile.domain}/"):
            page = await self.browser.fetch(url)
            profile.pages.append(page.record)
            if page.ok:
                return page
        return None

    async def _visit(self, profile: CompanyProfile, site: str, urls: list[str],
                     visited: set[str]) -> list[FetchedPage]:
        visited.update(canonical(url) for url in urls)
        fetched = await self.browser.fetch_all(urls)
        for page in fetched:
            if page.ok and not same_site(page.record.url, site):
                page.record.status, page.record.detail = "error", "redirects to another site"
        profile.pages.extend(page.record for page in fetched)
        return [page for page in fetched if page.ok]

    async def _extract(self, profile: CompanyProfile, site: str, pages: list[FetchedPage]) -> LLMExtraction | None:
        """Extract with the LLM, then keep only the facts that really appear on the pages."""
        profile.contact_points = collect_emails(pages, site)
        context = build_context([(p.record.url, p.html) for p in pages], self.settings.context_tokens)
        raw_tokens = sum(estimate_tokens(p.html) for p in pages)
        log.info("  context    ~%d tokens (raw HTML: ~%d)", estimate_tokens(context), raw_tokens)
        try:
            result = await self.llm.extract(profile.domain, context, profile.usage)
        except LLMError as exc:
            profile.errors.append(f"extraction failed: {exc}")
            return None
        profile.company_name = result.company_name.strip() or None
        profile.company_overview = first_sentences(result.company_overview, 2) or None
        profile.target_audience = result.target_audience.strip() or None
        profile.leadership = ground_people(result, context, self._outsiders)
        return result

    async def _plan(self, profile: CompanyProfile, missing: list[str], links: dict[str, str],
                    limit: int) -> list[str]:
        """Let the LLM decide where to look next; fall back to keyword ranking."""
        if not links:
            return []
        log.info("  missing    %s", ", ".join(missing))
        try:
            return await self.llm.plan_pages(profile.domain, missing, links, limit, profile.usage)
        except LLMError as exc:
            profile.errors.append(f"page planning failed: {exc}")
            return pick_pages(links, limit)

    async def _search_people(self, profile: CompanyProfile) -> None:
        """One web search per company, for founders the site does not name and missing LinkedIn URLs."""
        need_founders = not any(FOUNDER.search(p.title) for p in profile.leadership)
        unlinked = [p for p in profile.leadership if not p.linkedin_url][:MAX_PROFILE_LOOKUPS]
        if not need_founders and not unlinked:
            return
        company = f"{profile.company_name or profile.domain} ({profile.domain})"
        asks = []
        if need_founders:
            asks.append(f"Who are the current founders and CEO of {company}? Give full names and titles.")
        names = ", ".join(f"{p.name} ({p.title})" for p in unlinked)
        asks.append(f"Find LinkedIn profile URLs (linkedin.com/in/...) for {'them' if need_founders else ''}"
                    f"{' and ' if need_founders and names else ''}{names}{'' if need_founders else f' at {company}'}.")
        asks.append("Use as few searches as possible and do not open pages.")
        log.info("  searching  %s", "founders" + (f", {names}" if names else "") if need_founders else names)
        try:
            found = await self.llm.search(" ".join(asks), profile.usage)
            attach_profiles([p for p in profile.leadership if not p.linkedin_url], found.results)
            if need_founders:
                titles = "\n".join(f"{title} | {url}" for title, url in found.results)
                evidence = fold(f"{titles}\n{found.raw}")
                notes = f"{found.answer}\n\nRESULTS\n{titles}"[:6000]
                people = await self.llm.people_from_notes(company, notes, profile.usage)
                founders = [
                    Leader(name=p.name, title=p.title, source="web_search") for p in people.people
                    if p.relationship == "works_at_company" and FOUNDER.search(p.title)
                    and fold(p.name) in evidence
                ][:MAX_SEARCHED_LEADERS]
                # Search knows the founder title that the site left out, so it replaces the site's entry.
                names_found = {fold(p.name) for p in founders}
                profile.leadership = founders + [p for p in profile.leadership if fold(p.name) not in names_found]
                attach_profiles([p for p in founders if not p.linkedin_url], found.results)
        except LLMError as exc:
            profile.errors.append(str(exc))


def first_sentences(text: str, count: int) -> str:
    """The brief asks for two sentences; models sometimes write more."""
    return " ".join(re.split(r"(?<=[.!?])\s+(?=[A-Z])", text.strip())[:count])


def collect_emails(pages: list[FetchedPage], domain: str) -> list[ContactPoint]:
    points: dict[str, ContactPoint] = {}
    for page in pages:
        for email in find_emails(page.html, domain):
            points.setdefault(email, ContactPoint(email=email, source_url=page.record.url))
    return list(points.values())


def ground_people(result: LLMExtraction, context: str, outsiders: set[str]) -> list[Leader]:
    """Drop outsiders, people whose name is not in the source, and LinkedIn URLs that are not in it.

    `outsiders` remembers rejected people, so a later pass over the same site cannot let them back in.
    """
    text, profiles = fold(context), find_linkedin(context)
    leaders: dict[str, Leader] = {}
    for person in result.leadership:
        name = fold(person.name)
        if person.relationship != "works_at_company":
            log.info("  skipped    %s (%s)", person.name, person.relationship)
            outsiders.add(name)
        if name in outsiders:
            continue
        if not name or name not in text:
            log.warning("  dropped    %r: not found in the page text", person.name)
            continue
        on_page = bool(person.linkedin_url) and linkedin_key(person.linkedin_url or "") in profiles
        leaders.setdefault(name, Leader(
            name=person.name, title=person.title,
            linkedin_url=clean_linkedin(person.linkedin_url) if on_page and person.linkedin_url else None,
            linkedin_source="website" if on_page else None))
    return list(leaders.values())


def attach_profiles(people: list[Leader], results: list[tuple[str, str]]) -> None:
    """Accept a LinkedIn URL only when a real search result matches the person's name."""
    for person in people:
        for title, url in results:
            if linkedin_key(url) and name_matches_profile(person.name, url, title):
                person.linkedin_url, person.linkedin_source = clean_linkedin(url), "web_search"
                break


def find_gaps(profile: CompanyProfile) -> list[str]:
    gaps = []
    if not profile.leadership:
        gaps.append("founders, executives or team members (try team, press, news or blog pages)")
    elif not any(p.linkedin_url for p in profile.leadership):
        gaps.append("LinkedIn profiles of founders and executives")
    if not profile.contact_points:
        gaps.append("public contact emails (try contact, support, brand or privacy pages)")
    return gaps


def completeness(profile: CompanyProfile) -> float:
    """Share of the brief that was filled in. Facts from web search count for less."""
    leaders = profile.leadership
    from_site = any(p.source == "website" for p in leaders)
    linked = sum(bool(p.linkedin_url) for p in leaders) / len(leaders) if leaders else 0
    return (0.25 * bool(profile.company_overview) + 0.20 * bool(profile.target_audience)
            + 0.20 * bool(profile.contact_points)
            + (0.20 if from_site else 0.12 if leaders else 0) + 0.15 * linked)


def confidence(profile: CompanyProfile, llm_estimate: float | None) -> float:
    """Average the measured completeness with the LLM's own estimate."""
    if llm_estimate is None:
        return round(0.5 * completeness(profile), 2)
    return round(0.5 * completeness(profile) + 0.5 * min(max(llm_estimate, 0.0), 1.0), 2)


def final_status(profile: CompanyProfile) -> str:
    if not profile.company_overview:
        return "partial" if profile.contact_points else "failed"
    return "success" if profile.leadership and profile.contact_points and not profile.errors else "partial"
