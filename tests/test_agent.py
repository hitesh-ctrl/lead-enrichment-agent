"""Offline tests: a local web server plays the websites and a fake client plays the LLM."""
import asyncio
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from lead_agent import agent as agent_module
from lead_agent.agent import LeadAgent, attach_profiles, first_sentences, ground_people
from lead_agent.browser import BrowserSession, classify
from lead_agent.cleaner import build_context, estimate_tokens
from lead_agent.config import Settings
from lead_agent.contacts import find_emails
from lead_agent.discovery import candidates, normalize_domain, pick_pages
from lead_agent.llm import LLMError
from lead_agent.models import Leader, LLMExtraction, LLMPerson

SETTINGS = Settings(browser_channel=os.environ.get("BROWSER_CHANNEL"), page_timeout_ms=1500, use_search=False)


def person(name, relationship="works_at_company", url=None, title="CEO"):
    return LLMPerson(name=name, evidence="x", relationship=relationship, title=title, linkedin_url=url)


def extraction(*people, confidence=0.9):
    return LLMExtraction(company_name="Acme", company_overview="Acme makes APIs. It helps teams.",
                         target_audience="Developers", contact_emails=[], leadership=list(people),
                         confidence=confidence)


# --- pure functions ---------------------------------------------------------------------------

@pytest.mark.parametrize("raw", ["postman.com", "https://www.Postman.com/pricing?x=1", " POSTMAN.COM "])
def test_normalize_domain(raw):
    assert normalize_domain(raw) == "postman.com"


@pytest.mark.parametrize("raw", ["", "not a domain", "localhost", "http://"])
def test_normalize_domain_rejects_garbage(raw):
    with pytest.raises(ValueError):
        normalize_domain(raw)


def test_discovery_ranks_and_filters():
    links = [(f"https://acme.com{p}", "") for p in
             ("/login", "/about#team", "/about", "/pricing", "/contact-us", "/solutions/innovation-teams",
              "/jp/about", "/random")]
    links += [("https://other.com/about", ""), ("mailto:a@acme.com", "")]
    ranked = candidates(links, "acme.com", set())
    assert "https://other.com/about" not in ranked and "https://acme.com/login" not in ranked
    assert pick_pages(ranked, 3) == [f"https://acme.com/{p}" for p in ("about", "contact-us", "pricing")]


def test_emails_are_cleaned_and_limited_to_the_company():
    html = ('<a href="mailto:info@acme.com?subject=Hi">Mail</a> support@acme.com. sales [at] acme [dot] com '
            'x@gmail.com logo@2x.png <script>{"author":"private.person@acme.com"}</script>')
    assert find_emails(html, "acme.com") == ["support@acme.com", "sales@acme.com", "info@acme.com"]


def test_context_strips_noise_dedupes_and_respects_budget():
    filler = "".join(f"<p>Filler paragraph number {i} with nothing useful in it.</p>" for i in range(500))
    html = ("<nav>Menu</nav><script>evil()</script><style>.a{}</style><h1>Acme</h1><p>Shared intro text</p>"
            f"{filler}<p>Jane Doe</p><p>CEO and Co-Founder</p>"
            '<p><a href="https://www.linkedin.com/in/janedoe?x=1">LinkedIn</a></p>')
    context = build_context([("https://acme.com/", html), ("https://acme.com/about", html)], 500)
    assert estimate_tokens(context) <= 520
    assert "Jane Doe" in context and "https://www.linkedin.com/in/janedoe" in context
    assert "evil" not in context and "Menu" not in context
    assert context.count("Shared intro text") == 1


def test_grounding_drops_invented_and_unrelated_people():
    context = "Jane Doe CEO (https://www.linkedin.com/in/janedoe) Bob Buyer VP at Ring Sam Smith CTO"
    leaders = ground_people(extraction(
        person("Jane Doe", url="https://linkedin.com/in/janedoe/"),
        person("Bob Buyer", "customer_or_testimonial"),
        person("Sam Smith", url="https://www.linkedin.com/in/invented"),
        person("Ghost Person")), context, set())
    assert [(x.name, x.linkedin_url) for x in leaders] == [
        ("Jane Doe", "https://www.linkedin.com/in/janedoe"), ("Sam Smith", None)]


def test_overview_is_cut_to_two_sentences():
    assert first_sentences("Acme.io makes APIs. It helps teams. It is remote.", 2) == (
        "Acme.io makes APIs. It helps teams.")


def test_rejected_person_stays_rejected():
    outsiders = set()
    ground_people(extraction(person("Bob Buyer", "customer_or_testimonial")), "Bob Buyer", outsiders)
    assert ground_people(extraction(person("Bob Buyer")), "Bob Buyer", outsiders) == []


def test_testimonials_are_removed():
    quote = '"This product took us from zero to production in only two weeks, and we love it."'
    html = f"<h2>Loved</h2><p>{quote}</p><p>Bob Buyer</p><p>VP at Ring</p><p>Jane Doe</p><p>CEO</p>"
    context = build_context([("https://acme.com/", html)], 500)
    assert "Bob Buyer" not in context and "Jane Doe" in context


def test_search_result_must_match_the_name():
    jane = Leader(name="Jane Doe", title="CEO")
    attach_profiles([jane], [("John Roe - CEO", "https://linkedin.com/in/johnroe"),
                             ("Jane Doe - Acme", "https://linkedin.com/in/jd-123")])
    assert jane.linkedin_url == "https://www.linkedin.com/in/jd-123"


def test_challenge_page_with_http_200_is_blocked():
    assert classify(200, "Just a moment...", "Verify you are human")[0] == "blocked"


# --- the whole loop against a local site ------------------------------------------------------

PAGES = {
    "/": (200, '<h1>Acme</h1><a href="/about">About</a><a href="/pricing">Pricing</a>'
               '<a href="/contact">Contact</a><script>document.body.append("Rendered by JS info@localhost.test")'
               "</script>"),
    "/about": (200, "<p>Jane Doe</p><p>CEO</p>"),
    "/pricing": (404, "gone"),
    "/contact": (403, "Access denied"),
}


class Site(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/slow":
            time.sleep(3)
        status, body = PAGES.get(self.path, (404, "nope"))
        self.send_response(status)
        self.send_header("content-type", "text/html")
        self.end_headers()
        self.wfile.write(f"<html><body>{body}</body></html>".encode())

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def site():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


class FakeLLM:
    def __init__(self, fail=False):
        self.fail = fail
        self.contexts = []

    async def extract(self, domain, context, usage):
        self.contexts.append(context)
        if self.fail:
            raise LLMError("HTTP 429")
        return extraction(person("Jane Doe"))

    async def plan_pages(self, *args):
        return []


class LocalAgent(LeadAgent):
    """Sends the homepage request to the local server; 'down.test' stays unreachable."""

    base = ""

    async def _fetch_home(self, profile):
        if profile.domain == "down.test":
            return await super()._fetch_home(profile)
        page = await self.browser.fetch(self.base + "/")
        profile.pages.append(page.record)
        return page


def enrich(site, domains, llm):
    async def go():
        async with BrowserSession(SETTINGS) as browser:
            agent = LocalAgent(SETTINGS, browser, llm)
            agent.base = site
            return [await agent.enrich(d) for d in domains]
    return asyncio.run(go())


@pytest.fixture
def local_hosts(monkeypatch):
    monkeypatch.setattr(agent_module, "candidates",
                        lambda links, domain, exclude: {u: t for u, t in links if u not in exclude})


def test_batch_survives_bad_pages_and_dead_sites(site, local_hosts):
    llm = FakeLLM()
    good, dead, garbage = enrich(site, ["acme.test", "down.test", "not a domain"], llm)
    assert {p.url.rsplit("/", 1)[1]: p.status for p in good.pages} == {
        "": "ok", "about": "ok", "pricing": "not_found", "contact": "blocked"}
    assert "Rendered by JS" in llm.contexts[0]
    assert [x.name for x in good.leadership] == ["Jane Doe"]
    assert dead.status == "failed" and dead.errors == ["homepage could not be loaded"]
    assert garbage.status == "failed" and "not a valid domain" in garbage.errors[0]


def test_llm_outage_still_returns_a_profile(site, local_hosts):
    [profile] = enrich(site, ["acme.test"], FakeLLM(fail=True))
    assert profile.status == "failed" and "extraction failed" in profile.errors[0]
    assert len(profile.pages) == 4


def test_timeout_is_recorded(site):
    async def go():
        async with BrowserSession(SETTINGS) as browser:
            return await browser.fetch(site + "/slow", attempts=1)
    assert asyncio.run(go()).record.status == "timeout"
