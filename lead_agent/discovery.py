"""Find and rank the subpages worth reading."""
from __future__ import annotations

import re
from urllib.parse import urljoin, urlsplit, urlunsplit

# Path keyword -> usefulness for this brief.
KEYWORD_SCORES = {
    "about": 10, "team": 10, "leadership": 10, "company": 9, "contact": 9, "founder": 9,
    "press": 7, "pricing": 6, "sales": 5, "blog": 5, "news": 5, "support": 4, "careers": 4, "customers": 3, "privacy": 3, "brand": 2, "legal": 2,
    "enterprise": 2, "product": 2, "platform": 2,
}
# One page per group is enough at first, so that the page budget covers different facts.
GROUPS = [{"about", "company"}, {"team", "leadership", "founder"}, {"contact", "sales", "support"},
          {"press"}, {"blog", "news"}, {"pricing"}, {"privacy"}, {"careers"}, {"customers"}, {"enterprise", "product", "platform"}]
SKIP = re.compile(r"/(?:jp|ja|de|fr|es|pt|it|ko|zh|cn|nl)(?:-[a-z]{2})?/|/(?:solutions|category|tag)/|login|sign-?in|sign-?up|register|dashboard|/docs?/|\.(pdf|xml|txt|zip|png|jpg|svg)$", re.I)
EMAIL_PAGES = {"contact", "support", "press", "brand", "privacy", "legal"}
COMMON_PATHS = ("/about", "/company", "/team", "/contact", "/pricing")


def normalize_domain(raw: str) -> str:
    """'https://www.Example.com/x' -> 'example.com'. Raises ValueError when it is not a domain."""
    raw = raw.strip().lower()
    host = urlsplit(raw if "://" in raw else f"https://{raw}").hostname or ""
    host = host.removeprefix("www.")
    if not re.fullmatch(r"([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z][a-z0-9-]*[a-z0-9]", host):
        raise ValueError(f"not a valid domain: {raw!r}")
    return host


def canonical(url: str) -> str:
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc.lower(), parts.path.rstrip("/") or "/", "", ""))


def same_site(url: str, domain: str) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return host in (domain, f"www.{domain}")


def matched_keywords(url: str) -> set[str]:
    words = set(re.split(r"[^a-z]+", urlsplit(url).path.lower()))
    return {k for k in KEYWORD_SCORES if k in words or f"{k}s" in words}


def score(url: str) -> float:
    """Best keyword match, minus a small penalty for deep paths."""
    path = urlsplit(url).path.strip("/")
    best = max((KEYWORD_SCORES[k] for k in matched_keywords(url)), default=0)
    return best - 0.5 * path.count("/") - 0.02 * len(path)


def candidates(links: list[tuple[str, str]], domain: str, exclude: set[str]) -> dict[str, str]:
    """Same-site links as {canonical URL: link text}, best score first."""
    found: dict[str, str] = {}
    for href, text in links:
        if not href.startswith(("http://", "https://")) or not same_site(href, domain) or SKIP.search(href):
            continue
        url = canonical(href)
        if url not in exclude and urlsplit(url).path != "/":
            found.setdefault(url, " ".join(text.split())[:60])
    return dict(sorted(found.items(), key=lambda item: -score(item[0])))


def pick_pages(ranked: dict[str, str], limit: int) -> list[str]:
    """Take the best page from each keyword group."""
    chosen: list[str] = []
    used: set[int] = set()
    for url in ranked:
        keywords = matched_keywords(url)
        group = next((i for i, g in enumerate(GROUPS) if g & keywords), None)
        if group is None or group in used:
            continue
        used.add(group)
        chosen.append(url)
        if len(chosen) == limit:
            break
    return chosen


def email_pages(ranked: dict[str, str], limit: int) -> list[str]:
    """Pages that usually publish a contact address."""
    return [url for url in ranked if matched_keywords(url) & EMAIL_PAGES and "/blog/" not in url][:limit]


def guessed_pages(base_url: str) -> list[str]:
    """Conventional paths, for homepages that expose no useful links."""
    return [urljoin(base_url, path) for path in COMMON_PATHS]
