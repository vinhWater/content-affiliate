from typing import Literal
from pydantic import BaseModel, Field


class Audience(BaseModel):
    persona: str
    intent: str


class PainPoint(BaseModel):
    text: str
    evidence: list[str] = Field(default_factory=list)
    weight: float = Field(ge=0, le=1)


class Product(BaseModel):
    name: str
    affiliate_url: str
    facts: dict[str, str] = Field(default_factory=dict)
    fact_sources: list[str] = Field(default_factory=list)


class OutlineItem(BaseModel):
    h2: str
    points: list[str] = Field(default_factory=list)
    evidence: list[str] = Field(default_factory=list)


class Brief(BaseModel):
    schema_version: Literal["brief.v1"]
    brief_id: str
    research_id: str
    topic: str
    audience: Audience
    pain_points: list[PainPoint]
    products: list[Product]
    angle: str
    outline: list[OutlineItem]
    formats: list[str]
    eeat_requirements: list[str] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)
    lang: str = "en"