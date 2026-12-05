from typing import List, Dict, Any, Optional
from pydantic import BaseModel, Field

class InputItem(BaseModel):
    type: str = Field(..., description="url | text | keyword | file")
    url: Optional[str] = None
    content: Optional[str] = None
    value: Optional[str] = None
    role: Optional[str] = Field(
        None,
        description=(
            "competitor_article | product_page | user_experience | user_text | "
            "review | user_file | search_term"
        ),
    )

class BudgetConfig(BaseModel):
    max_sources: int = 15
    max_llm_cost_usd: float = 0.5

class ResearchRequest(BaseModel):
    schema_version: str = "research_request.v1"
    request_id: str
    goal: str = "affiliate buying guide"
    inputs: List[InputItem] = []
    budget: BudgetConfig = Field(default_factory=BudgetConfig)
    allow_web_research: bool = True
    lang: str = "vi"
    # Thêm ở B2.3, tương thích ngược (có giá trị mặc định nên request cũ vẫn hợp lệ).
    # Chứa kết quả của Input Normalizer: chế độ đầu vào đã nhận ra, số liệu khử
    # trùng lặp, và thông tin rút được từ văn bản dài ở chế độ B (chủ đề, sản phẩm
    # được nhắc tới, claim cần kiểm chứng, câu hỏi còn bỏ ngỏ).
    # README mục 4.7 đòi báo cáo đánh giá phải "so sánh chất lượng giữa các chế độ
    # đầu vào", nên chế độ đã dùng phải được ghi lại cùng request.
    notes: Dict[str, Any] = Field(
        default_factory=dict,
        description="Kết quả chuẩn hoá đầu vào: chế độ, số liệu, thông tin rút từ văn bản",
    )
