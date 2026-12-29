"""Schemas. The LLM* models are sent to the LLM as strict JSON Schemas."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


Relationship = Literal["works_at_company", "customer_or_testimonial", "investor_or_advisor", "former_or_unclear"]


class LLMPerson(BaseModel):
    name: str = Field(description="First and last name only, no nicknames in brackets")
    evidence: str = Field(description="Short phrase from the source that shows who this person works for")
    relationship: Relationship = Field(description="Relation to the target company, judged from the evidence")
    title: str = Field(description="Job title only, without the company name")
    linkedin_url: str | None = Field(description="Profile URL only if it appears in the source, else null")


class LLMExtraction(BaseModel):
    company_name: str
    company_overview: str = Field(description="Exactly two concise sentences on what the company does")
    target_audience: str = Field(description="One sentence: who the product is built for")
    contact_emails: list[str] = Field(description="Public company emails found in the source")
    leadership: list[LLMPerson] = Field(
        description="Named people with a job title, each labelled with their relationship to the company"
    )
    confidence: float = Field(description="0.0 to 1.0: how complete and well supported the data is")


class LLMPagePlan(BaseModel):
    urls: list[str] = Field(description="URLs copied exactly from the candidate list, best first")


class LLMPeople(BaseModel):
    people: list[LLMPerson]


Source = Literal["website", "web_search"]


class ContactPoint(BaseModel):
    email: str
    source_url: str


class Leader(BaseModel):
    name: str
    title: str
    linkedin_url: str | None = None
    source: Source = "website"
    linkedin_source: Source | None = None


class PageRecord(BaseModel):
    url: str
    status: Literal["ok", "not_found", "blocked", "timeout", "disallowed", "error"]
    http_status: int | None = None
    detail: str | None = None


class Usage(BaseModel):
    llm_calls: int = 0
    models: list[str] = []
    web_searches: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    estimated_cost_usd: float = 0.0


class CompanyProfile(BaseModel):
    domain: str
    status: Literal["success", "partial", "failed"] = "failed"
    company_name: str | None = None
    company_overview: str | None = None
    target_audience: str | None = None
    contact_points: list[ContactPoint] = []
    leadership: list[Leader] = []
    confidence_score: float = 0.0
    pages: list[PageRecord] = []
    usage: Usage = Usage()
    errors: list[str] = []
    duration_seconds: float = 0.0
