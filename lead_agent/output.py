"""Write results as JSON or CSV."""
from __future__ import annotations

import csv
import json
from pathlib import Path

from .models import CompanyProfile


def write_json(profiles: list[CompanyProfile], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = [profile.model_dump(mode="json") for profile in profiles]
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def write_csv(profiles: list[CompanyProfile], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["domain", "status", "company_name", "company_overview", "target_audience", "emails",
                         "leadership", "confidence_score", "input_tokens", "output_tokens", "estimated_cost_usd"])
        for p in profiles:
            people = "; ".join(f"{x.name} ({x.title}) {x.linkedin_url or ''}".strip() for x in p.leadership)
            writer.writerow([p.domain, p.status, p.company_name, p.company_overview, p.target_audience,
                             "; ".join(c.email for c in p.contact_points), people, p.confidence_score,
                             p.usage.input_tokens, p.usage.output_tokens, p.usage.estimated_cost_usd])


def write(profiles: list[CompanyProfile], path: Path) -> None:
    (write_csv if path.suffix.lower() == ".csv" else write_json)(profiles, path)
