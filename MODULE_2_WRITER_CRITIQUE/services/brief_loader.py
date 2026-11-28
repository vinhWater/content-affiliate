import json
from pathlib import Path

from pydantic import ValidationError

from schemas.brief import Brief


def load_brief(path: str | Path) -> Brief:
    """Đọc file JSON và validate theo schema brief.v1."""
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"Không tìm thấy file brief: {path}")

    with path.open(encoding="utf-8") as f:
        data = json.load(f)

    try:
        return Brief.model_validate(data)
    except ValidationError as e:
        raise ValueError(f"Brief không hợp lệ ({path.name}):\n{e}") from e