"""
Content brief — định dạng dữ liệu Module 1 giao cho Module 2
=============================================================

LỊCH SỬ PHIÊN BẢN
-----------------
brief.v1 (bản đầu)
    pain_points, products, outline, gaps, eeat_requirements, metadata

brief.v2 (21/11/2026) — THÊM, tương thích ngược
    + audience_insights: desire và objection đã gom cụm, kèm evidence
    + outline[].h3: mục con, để Module 2 chia nhỏ section khi cần

Vì sao nâng version: Pain-point Analyst (B1.2) rút ra ba loại insight —
pain, desire, objection — nhưng v1 chỉ có chỗ cho `pain_points`. Hai loại còn
lại phải nhét vào `metadata`, nơi không có hợp đồng dữ liệu nên Module 2 không
biết mà dùng. Objection đặc biệt quan trọng vì Module 2 có agent xử lý phản đối.

Tương thích ngược: mọi trường mới đều có giá trị mặc định, nên code đọc theo v1
vẫn chạy bình thường với brief v2. Theo quy ước ở README mục 2, nhóm Module 2
cần được thông báo về bản v2 này.
"""

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

SCHEMA_VERSION = "brief.v2"


class Audience(BaseModel):
    persona: str
    intent: str = "commercial investigation"


class PainPoint(BaseModel):
    """Một vấn đề người dùng đang gặp, đã gom cụm từ nhiều nguồn."""

    text: str
    evidence: List[str] = Field(
        default_factory=list,
        description="Id nguồn tra được trong EvidenceRegistry, ví dụ review:3, user_experience:1",
    )
    weight: float = Field(
        0.8, description="Độ quan trọng trong [0,1] = f(severity, frequency, có trải nghiệm thật)"
    )


class AudienceInsight(BaseModel):
    """
    Một mong muốn (desire) hoặc lý do chần chừ (objection) của người mua.

    Thêm ở brief.v2. Cùng cấu trúc với `PainPoint` nhưng giữ thêm `severity` và
    `frequency` để Module 2 biết insight này đến từ bao nhiêu nguồn.
    """

    text: str
    evidence: List[str] = Field(default_factory=list)
    weight: float = 0.5
    severity: int = Field(3, description="Mức độ 1-5")
    frequency: int = Field(1, description="Số nguồn nhắc tới insight này")


class AudienceInsights(BaseModel):
    """Chân dung người mua rút ra từ các nguồn — thêm ở brief.v2."""

    summary: str = Field("", description="Một câu tóm tắt chân dung người mua")
    desires: List[AudienceInsight] = Field(default_factory=list)
    objections: List[AudienceInsight] = Field(default_factory=list)


class ProductItem(BaseModel):
    name: str
    affiliate_url: Optional[str] = ""
    facts: Dict[str, Any] = Field(default_factory=dict, description="price, warranty, key specs")
    fact_sources: List[str] = Field(default_factory=list)


class OutlineSection(BaseModel):
    h2: str
    points: List[str] = Field(default_factory=list)
    evidence: List[str] = Field(default_factory=list)
    h3: List[str] = Field(default_factory=list, description="Mục con, thêm ở brief.v2")


class ContentBrief(BaseModel):
    schema_version: str = SCHEMA_VERSION
    brief_id: str
    research_id: str
    topic: str
    audience: Audience
    pain_points: List[PainPoint] = []
    audience_insights: AudienceInsights = Field(
        default_factory=AudienceInsights,
        description="Desire và objection đã gom cụm — thêm ở brief.v2",
    )
    products: List[ProductItem] = []
    angle: str = "comparison + buying guide"
    outline: List[OutlineSection] = []
    formats: List[str] = ["blog", "video_script"]
    eeat_requirements: List[str] = [
        "first-hand experience notes",
        "cite sources",
        "affiliate disclosure",
    ]
    gaps: List[str] = Field(
        default_factory=list, description="Unresolved questions or missing facts"
    )
    lang: str = "vi"
    metadata: Dict[str, Any] = Field(
        default_factory=dict, description="Token usage, cost, latency, budget, validation"
    )
