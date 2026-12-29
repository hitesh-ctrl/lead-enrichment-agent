"""Turn rendered HTML into a small, relevant Markdown context for the LLM."""
from __future__ import annotations

import re

from bs4 import BeautifulSoup, Comment
from markdownify import markdownify

NOISE_TAGS = ["script", "style", "noscript", "template", "svg", "iframe", "form", "nav", "footer", "img",
              "video", "canvas", "button", "head", "blockquote"]
NOISE_ATTRS = re.compile(r"cookie|consent|newsletter|breadcrumb|navbar|mega-?menu|testimonial", re.I)
SIGNALS = [
    (re.compile(r"\b(co-?founders?|founders?|ceo|cto|coo|cfo|cro|cmo|cpo|chief \w+ officer|president|[se]?vp)\b", re.I), 6),
    (re.compile(r"linkedin\.com/in/", re.I), 6),
    (re.compile(r"[\w.+-]+@[\w-]+\.\w+"), 4),
    (re.compile(r"\b(our mission|we are|is (a|an|the)|platform for|built for|helps?|founded)\b", re.I), 3),
    (re.compile(r"\b(developers?|teams?|enterprises?|startups?|customers)\b", re.I), 1),
]
QUOTE = re.compile(r"^[>*_\s]*[\"\u201c].{60,}", re.S)
NEIGHBOURS = 3  # names, titles and profile links often sit in adjacent blocks


def estimate_tokens(text: str) -> int:
    return len(text) // 4


def to_blocks(html: str) -> list[str]:
    """Strip boilerplate and return the page's Markdown blocks."""
    soup = BeautifulSoup(html, "lxml")
    for node in soup(NOISE_TAGS):
        node.decompose()
    for comment in soup.find_all(string=lambda s: isinstance(s, Comment)):
        comment.extract()
    for node in soup.find_all(attrs={"class": NOISE_ATTRS}) + soup.find_all(id=NOISE_ATTRS):
        if node.name not in ("html", "body", "main") and not node.decomposed:
            node.decompose()
    for link in soup.find_all("a"):
        href = str(link.get("href", ""))
        if "linkedin.com/in/" in href:  # the only links the LLM needs
            link.replace_with(f" {link.get_text(' ', strip=True)} ({href.split('?')[0]}) ")
        else:
            link.unwrap()
    markdown = markdownify(str(soup.body or soup), heading_style="ATX", escape_underscores=False,
                           escape_asterisks=False)
    blocks = (re.sub(r"\s+", " ", block).strip() for block in re.split(r"\n\s*\n", markdown))
    return drop_testimonials([b for b in blocks if len(b) > 1])


def drop_testimonials(blocks: list[str]) -> list[str]:
    """Remove customer quotes and the name and title under them, which look like leadership data."""
    kept: list[str] = []
    attribution = 0
    for block in blocks:
        if QUOTE.match(block):
            attribution = 2
        elif attribution and len(block) < 60 and not block.startswith("#"):
            attribution -= 1
        else:
            attribution = 0
            kept.append(block)
    return kept


def select_blocks(blocks: list[str], token_budget: int) -> str:
    """Keep the opening of the page and the blocks with the strongest signals, in page order."""
    if estimate_tokens("\n".join(blocks)) <= token_budget:
        return "\n".join(blocks)
    scores = [sum(weight for pattern, weight in SIGNALS if pattern.search(b)) for b in blocks]
    ranked = list(range(min(6, len(blocks))))
    for i in sorted(range(len(blocks)), key=lambda i: -scores[i]):
        if scores[i] > 0:
            ranked.append(i)
            if scores[i] >= 6:
                ranked.extend(range(max(0, i - NEIGHBOURS), min(len(blocks), i + NEIGHBOURS + 1)))
    kept: set[int] = set()
    remaining = token_budget * 4
    for i in dict.fromkeys(ranked):
        cost = min(len(blocks[i]), 800) + 1
        if cost <= remaining:
            kept.add(i)
            remaining -= cost
    return "\n".join(blocks[i][:800] for i in sorted(kept))


def build_context(pages: list[tuple[str, str]], token_budget: int) -> str:
    """Combine (url, html) pages. Blocks repeated across pages are sent once."""
    if not pages:
        return ""
    seen: set[str] = set()
    sections: list[str] = []
    remaining = token_budget
    for index, (url, html) in enumerate(pages):
        fresh = []
        for block in to_blocks(html):
            if block not in seen:
                seen.add(block)
                fresh.append(block)
        share = remaining // (len(pages) - index)  # unused budget rolls over to later pages
        section = f"## PAGE {url}\n{select_blocks(fresh, share)}"
        remaining -= estimate_tokens(section)
        sections.append(section)
    return "\n\n".join(sections)
