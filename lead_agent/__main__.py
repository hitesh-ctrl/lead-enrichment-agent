"""Command line entry point: python -m lead_agent postman.com supabase.com vapi.ai"""
from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from pathlib import Path

from playwright.async_api import Error as BrowserError

from .agent import LeadAgent
from .browser import BrowserSession
from .config import Settings
from .llm import LLMClient
from .models import CompanyProfile
from .output import write


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="lead_agent", description="Enrich company domains into structured leads.")
    parser.add_argument("domains", nargs="*", help="company domains, e.g. postman.com")
    parser.add_argument("-f", "--file", type=Path, help="text file with one domain per line")
    parser.add_argument("-o", "--output", type=Path, default=Path("output/output.json"), help=".json or .csv path")
    parser.add_argument("--max-pages", type=int, help="page budget per domain")
    parser.add_argument("--no-search", action="store_true", help="skip the web search for founders")
    args = parser.parse_args()
    if args.file:
        try:
            lines = args.file.read_text(encoding="utf-8").splitlines()
        except OSError as exc:
            parser.error(f"cannot read {args.file}: {exc.strerror}")
        args.domains += [s for line in lines if (s := line.strip()) and not s.startswith("#")]
    args.domains = list(dict.fromkeys(args.domains))
    if not args.domains:
        parser.error("give at least one domain, or --file")
    return args


async def run(domains: list[str], settings: Settings, output: Path) -> list[CompanyProfile]:
    profiles: list[CompanyProfile] = []
    async with BrowserSession(settings) as browser:
        agent = LeadAgent(settings, browser, LLMClient(settings))
        for domain in domains:  # one at a time, to stay inside the LLM's tokens-per-minute limit
            profiles.append(await agent.enrich(domain))
            write(profiles, output)  # save after each domain so an interruption loses nothing
    return profiles


def print_summary(profiles: list[CompanyProfile], output: Path) -> None:
    print(f"\n{'DOMAIN':<20}{'STATUS':<10}{'CONF':<6}{'EMAILS':<8}{'PEOPLE':<8}{'TOKENS':<9}{'COST':<10}TIME")
    for p in profiles:
        tokens = p.usage.input_tokens + p.usage.output_tokens
        print(f"{p.domain:<20}{p.status:<10}{p.confidence_score:<6}{len(p.contact_points):<8}{len(p.leadership):<8}"
              f"{tokens:<9}${p.usage.estimated_cost_usd:<9.4f}{p.duration_seconds}s")
    print(f"\nSaved to {output}")


def main() -> int:
    args = parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stderr)
    for noisy, level in (("httpx", logging.WARNING), ("httpx2", logging.WARNING), ("google_genai", logging.ERROR)):
        logging.getLogger(noisy).setLevel(level)
    settings = Settings.from_env(max_pages=args.max_pages, use_search=False if args.no_search else None)
    if not (settings.groq_api_key or settings.gemini_api_key):
        print("No API key found. Copy .env.example to .env and set GROQ_API_KEY.", file=sys.stderr)
        return 2
    try:
        profiles = asyncio.run(run(args.domains, settings, args.output))
    except BrowserError as exc:
        print(f"Could not start the browser: {exc.message.splitlines()[0]}\n"
              "Run: playwright install chromium", file=sys.stderr)
        return 1
    print_summary(profiles, args.output)
    return 0 if any(p.status != "failed" for p in profiles) else 1


if __name__ == "__main__":
    raise SystemExit(main())
