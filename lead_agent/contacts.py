"""Deterministic facts (emails, LinkedIn URLs) that also ground the LLM's answers."""
from __future__ import annotations

import re
import unicodedata
from urllib.parse import unquote

from bs4 import BeautifulSoup

EMAIL = re.compile(r"(?<![\w.+-])[a-z0-9][\w.+-]*@(?:[a-z0-9-]+\.)+[a-z]{2,}", re.I)
OBFUSCATED = re.compile(r"\s*[\[(]\s*(at|dot)\s*[\])]\s*", re.I)
LINKEDIN_PROFILE = re.compile(r"https?://(?:[a-z]{2,3}\.)?linkedin\.com/in/[\w%-]+", re.I)


def find_emails(html: str, domain: str) -> list[str]:
    """Published emails on the company's own domain: visible text and mailto links only.

    Script payloads are ignored, because they can leak staff addresses that the page never shows.
    """
    soup = BeautifulSoup(html, "lxml")
    mailtos = [unquote(str(a["href"])[7:]) for a in soup.select('a[href^="mailto:"]')]
    for node in soup(["script", "style", "template", "noscript"]):
        node.decompose()
    text = " ".join([soup.get_text(" "), *mailtos])
    text = OBFUSCATED.sub(lambda m: "@" if m.group(1).lower() == "at" else ".", text)
    found = []
    for match in EMAIL.findall(text):
        email = match.lower()
        host = email.split("@")[1]
        if host == domain or host.endswith(f".{domain}"):
            found.append(email)
    return list(dict.fromkeys(found))


def linkedin_key(url: str) -> str:
    """Compare profiles by slug, ignoring country subdomains and query strings."""
    match = re.search(r"linkedin\.com/in/([\w%-]+)", url, re.I)
    return match.group(1).lower() if match else ""


def clean_linkedin(url: str) -> str:
    return f"https://www.linkedin.com/in/{linkedin_key(url)}"


def find_linkedin(text: str) -> set[str]:
    return {linkedin_key(url) for url in LINKEDIN_PROFILE.findall(text)}


def fold(text: str) -> str:
    """Lowercase, strip accents and collapse whitespace."""
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return " ".join(plain.lower().split())


def name_matches_profile(name: str, url: str, title: str = "") -> bool:
    """True when a search result's title or slug contains the person's first and last name."""
    parts = re.findall(r"[a-z]+", fold(name))
    if len(parts) < 2:
        return False
    first, last = parts[0], parts[-1]
    slug = linkedin_key(url)
    title_words = set(re.findall(r"[a-z]+", fold(title)))
    return {first, last} <= title_words or (first in slug and last in slug)
