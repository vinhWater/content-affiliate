"""
LLMProvider — tầng gọi LLM có phân tầng mô hình & đếm chi phí
=============================================================
Bước B0.1 trong kế hoạch triển khai Module 1.

Mọi sub-agent (Pain-point Analyst, Fact Collector, SERP Analyst, Gap-filling,
Insight Synthesizer) đều gọi LLM **qua file này**, không gọi trực tiếp API.
Nhờ đó cả hệ thống có một chỗ duy nhất để:

1. **Phân tầng mô hình** (README mục 4.4): `tier="cheap"` cho trích xuất / phân loại /
   tóm tắt từng nguồn, `tier="strong"` cho bước tổng hợp cuối.
2. **Đếm token và chi phí**: mỗi lời gọi ghi một dòng vào `UsageLedger`.
3. **Chạy không cần API key**: `LLM_MODE=mock` sinh dữ liệu giả lập hợp lệ theo schema.
4. **Đổi nhà cung cấp bằng cấu hình**: OpenAI / Anthropic / Gemini / mọi endpoint
   tương thích OpenAI (OpenRouter, Groq, DeepSeek, Ollama, LM Studio).

Cách dùng nhanh
---------------
    from module_1.llm import LLMProvider

    llm = LLMProvider()

    # 1) Gọi lấy văn bản
    res = llm.complete("Tóm tắt review này trong 2 câu", tier="cheap", agent="pain_point")
    print(res.text)

    # 2) Lấy cả usage (tương thích kiểu bộ đôi text, usage)
    text, usage = llm.complete("xin chào", tier="cheap")

    # 3) Bắt buộc trả JSON theo schema
    schema = {
        "type": "object",
        "properties": {
            "pain_points": {
                "type": "array",
                "items": {"type": "object", "properties": {
                    "text": {"type": "string"},
                    "evidence_ids": {"type": "array", "items": {"type": "string"}},
                    "severity": {"type": "number"},
                }},
            }
        },
    }
    data = llm.complete_json("Phân tích pain point từ review sau...", schema, tier="cheap")

    print(llm.ledger.summary())

Tự kiểm tra:
    python -m module_1.llm.provider
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
import threading
from dataclasses import dataclass, field
from typing import Any, Dict, Iterator, List, Optional, Tuple

import httpx

# Cho phép chạy trực tiếp file này (python module_1/llm/provider.py)
if __package__ in (None, ""):
    sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "../..")))
    from module_1.llm.ledger import LLMUsage, UsageLedger
    from module_1.llm.mock_engine import mock_json_text, mock_text
    from module_1.llm.pricing import describe_pricing, estimate_cost_usd, estimate_tokens
else:
    from .ledger import LLMUsage, UsageLedger
    from .mock_engine import mock_json_text, mock_text
    from .pricing import describe_pricing, estimate_cost_usd, estimate_tokens


# ============================================================
# 0. IN LOG AN TOÀN TRÊN WINDOWS
# ============================================================
# Console Windows mặc định dùng cp1252/cp437; khi stdout bị chuyển hướng
# (pipe, uvicorn, n8n) thì print tiếng Việt có dấu sẽ ném UnicodeEncodeError
# và làm sập cả luồng nghiên cứu. Hai hàm dưới đây xử lý việc đó.

def enable_utf8_console() -> None:
    """Chuyển stdout/stderr sang UTF-8. Gọi ở đầu các script chạy tay."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except Exception:
            pass  # Môi trường không cho đổi (IDE, notebook) — bỏ qua


def safe_print(message: str) -> None:
    """In log mà không bao giờ ném lỗi encoding."""
    try:
        print(message)
    except UnicodeEncodeError:
        encoding = getattr(sys.stdout, "encoding", None) or "ascii"
        print(message.encode(encoding, errors="replace").decode(encoding, errors="replace"))


# ============================================================
# 1. LỖI
# ============================================================

class LLMError(RuntimeError):
    """Lỗi chung của tầng LLM."""


class LLMAuthError(LLMError):
    """Thiếu hoặc sai API key."""


class LLMRateLimitError(LLMError):
    """Bị nhà cung cấp chặn vì gọi quá nhanh (429)."""


class LLMResponseError(LLMError):
    """Nhà cung cấp trả về nội dung không đọc được."""


# ============================================================
# 2. CẤU HÌNH
# ============================================================

TIERS = ("cheap", "strong")

# Model mặc định theo từng nhà cung cấp: (cheap, strong)
# Chọn theo bảng giá tháng 11/2026 — xem module_1/llm/pricing.py
DEFAULT_MODELS: Dict[str, Tuple[str, str]] = {
    "openai": ("gpt-6-luna", "gpt-6.2-sol"),
    "anthropic": ("claude-haiku-5.5", "claude-sonnet-5.5"),
    "gemini": ("gemini-2.5-flash-lite", "gemini-3.1-pro"),
    "openai_compatible": ("local", "local"),
}

DEFAULT_BASE_URLS: Dict[str, str] = {
    "openai": "https://api.openai.com/v1",
    "anthropic": "https://api.anthropic.com/v1",
    "gemini": "https://generativelanguage.googleapis.com/v1beta",
    "openai_compatible": "http://localhost:11434/v1",  # Ollama
}

# Biến môi trường chứa API key, xét theo thứ tự
_API_KEY_ENV: Dict[str, Tuple[str, ...]] = {
    "openai": ("LLM_API_KEY", "OPENAI_API_KEY"),
    "anthropic": ("LLM_API_KEY", "ANTHROPIC_API_KEY"),
    "gemini": ("LLM_API_KEY", "GOOGLE_API_KEY", "GEMINI_API_KEY"),
    "openai_compatible": ("LLM_API_KEY", "OPENAI_API_KEY"),
}


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in ("1", "true", "yes", "y", "on")


def _env_float(name: str) -> Optional[float]:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return None
    try:
        return float(raw)
    except ValueError:
        return None


def _env_int(name: str, default: Optional[int] = None) -> Optional[int]:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError:
        return default


@dataclass
class LLMConfig:
    """Cấu hình đọc từ biến môi trường / file .env."""

    mode: str = "mock"                  # mock | live
    provider: str = "openai"            # openai | anthropic | gemini | openai_compatible
    model_cheap: str = "gpt-6-luna"
    model_strong: str = "gpt-6.2-sol"
    api_key: Optional[str] = None
    base_url: str = "https://api.openai.com/v1"
    timeout_s: float = 60.0
    max_retries: int = 2
    temperature: Optional[float] = None    # None = không gửi, dùng mặc định của model
    max_tokens: Optional[int] = None       # None = không gửi (trừ Anthropic, bắt buộc)
    verbose: bool = True

    @classmethod
    def from_env(cls, load_dotenv_file: bool = True) -> "LLMConfig":
        if load_dotenv_file:
            _load_dotenv()

        provider = (os.getenv("LLM_PROVIDER") or "openai").strip().lower()
        if provider not in DEFAULT_MODELS:
            raise LLMError(
                f"LLM_PROVIDER='{provider}' không hợp lệ. "
                f"Chọn một trong: {', '.join(DEFAULT_MODELS)}"
            )

        mode = (os.getenv("LLM_MODE") or "mock").strip().lower()
        if mode not in ("mock", "live"):
            raise LLMError(f"LLM_MODE='{mode}' không hợp lệ. Chỉ nhận 'mock' hoặc 'live'.")

        default_cheap, default_strong = DEFAULT_MODELS[provider]
        api_key = next(
            (os.getenv(name) for name in _API_KEY_ENV[provider] if os.getenv(name)),
            None,
        )

        return cls(
            mode=mode,
            provider=provider,
            model_cheap=(os.getenv("LLM_MODEL_CHEAP") or default_cheap).strip(),
            model_strong=(os.getenv("LLM_MODEL_STRONG") or default_strong).strip(),
            api_key=api_key,
            base_url=(os.getenv("LLM_BASE_URL") or DEFAULT_BASE_URLS[provider]).strip().rstrip("/"),
            timeout_s=float(_env_float("LLM_TIMEOUT") or 60.0),
            max_retries=int(_env_int("LLM_MAX_RETRIES", 2) or 0),
            temperature=_env_float("LLM_TEMPERATURE"),
            max_tokens=_env_int("LLM_MAX_TOKENS"),
            verbose=_env_bool("LLM_VERBOSE", True),
        )

    def model_for(self, tier: str) -> str:
        if tier not in TIERS:
            raise LLMError(f"tier='{tier}' không hợp lệ. Chỉ nhận {TIERS}.")
        return self.model_cheap if tier == "cheap" else self.model_strong

    def describe(self) -> str:
        key_state = "có" if self.api_key else "KHÔNG CÓ"
        return (
            f"LLMConfig(mode={self.mode}, provider={self.provider}, api_key={key_state})\n"
            f"  cheap  -> {describe_pricing(self.model_cheap)}\n"
            f"  strong -> {describe_pricing(self.model_strong)}"
        )


def _load_dotenv() -> None:
    """Nạp module_1/.env nếu có (ưu tiên biến môi trường đã đặt sẵn)."""
    env_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env")
    try:
        from dotenv import load_dotenv  # type: ignore

        load_dotenv(env_path, override=False)
        return
    except ImportError:
        pass

    # Dự phòng khi chưa cài python-dotenv: tự đọc file .env
    if not os.path.exists(env_path):
        return
    with open(env_path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key, value = key.strip(), value.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = value


# ============================================================
# 3. KẾT QUẢ TRẢ VỀ
# ============================================================

@dataclass
class LLMResponse:
    """
    Kết quả một lời gọi LLM.

    Có thể dùng như một bộ đôi để tương thích cách viết ngắn:
        text, usage = llm.complete(...)
    """

    text: str
    usage: LLMUsage
    data: Optional[Any] = None          # Kết quả đã parse JSON (nếu yêu cầu JSON)
    raw: Optional[Dict[str, Any]] = None

    def __iter__(self) -> Iterator[Any]:
        yield self.text
        yield self.usage

    def json(self) -> Any:
        """Trả về dữ liệu JSON đã parse; parse lại từ text nếu cần."""
        if self.data is not None:
            return self.data
        self.data = _parse_json_loose(self.text)
        return self.data


# ============================================================
# 4. ADAPTER CHO TỪNG NHÀ CUNG CẤP
# ============================================================

class _BaseAdapter:
    """Khung chung: gửi HTTP có retry, trả về (text, prompt_tokens, completion_tokens)."""

    name = "base"

    def __init__(self, config: LLMConfig):
        self.config = config

    # --- phần các adapter con phải cài đặt ---

    def build_request(
        self, *, model: str, prompt: str, system: Optional[str], json_mode: bool,
        temperature: Optional[float], max_tokens: Optional[int],
    ) -> Tuple[str, Dict[str, str], Dict[str, Any]]:
        raise NotImplementedError

    def parse_response(self, data: Dict[str, Any]) -> Tuple[str, int, int]:
        raise NotImplementedError

    # --- phần dùng chung ---

    def chat(
        self, *, model: str, prompt: str, system: Optional[str] = None, json_mode: bool = False,
        temperature: Optional[float] = None, max_tokens: Optional[int] = None,
    ) -> Tuple[str, int, int, Dict[str, Any]]:
        url, headers, payload = self.build_request(
            model=model, prompt=prompt, system=system, json_mode=json_mode,
            temperature=temperature, max_tokens=max_tokens,
        )
        data = self._post_with_retry(url, headers, payload)
        text, pt, ct = self.parse_response(data)
        return text, pt, ct, data

    def _post_with_retry(self, url: str, headers: Dict[str, str], payload: Dict[str, Any]) -> Dict[str, Any]:
        last_error: Optional[Exception] = None
        attempts = max(1, self.config.max_retries + 1)

        for attempt in range(attempts):
            try:
                with httpx.Client(timeout=self.config.timeout_s) as client:
                    resp = client.post(url, headers=headers, json=payload)

                if resp.status_code in (401, 403):
                    raise LLMAuthError(
                        f"{self.name}: API key bị từ chối ({resp.status_code}). "
                        f"Kiểm tra LLM_API_KEY trong module_1/.env. Chi tiết: {resp.text[:300]}"
                    )
                if resp.status_code == 429:
                    raise LLMRateLimitError(f"{self.name}: bị giới hạn tần suất (429). {resp.text[:200]}")
                if resp.status_code >= 500:
                    raise LLMError(f"{self.name}: lỗi phía nhà cung cấp ({resp.status_code}). {resp.text[:200]}")
                if resp.status_code >= 400:
                    # Lỗi do request của mình → báo ngay, retry không giúp được gì
                    raise LLMResponseError(f"{self.name}: request không hợp lệ ({resp.status_code}). {resp.text[:400]}")

                return resp.json()

            except (LLMAuthError, LLMResponseError):
                raise
            except (LLMRateLimitError, LLMError, httpx.HTTPError) as exc:
                last_error = exc
                if attempt < attempts - 1:
                    wait = 1.5 * (2 ** attempt)
                    if self.config.verbose:
                        safe_print(f"  [LLM] Lỗi '{type(exc).__name__}', thử lại sau {wait:.1f}s "
                                   f"({attempt + 1}/{attempts - 1})")
                    time.sleep(wait)

        raise LLMError(f"{self.name}: thất bại sau {attempts} lần thử. Lỗi cuối: {last_error}")

    def _require_key(self) -> str:
        if not self.config.api_key:
            raise LLMAuthError(
                f"{self.name}: chưa có API key. Đặt LLM_API_KEY trong module_1/.env, "
                f"hoặc đặt LLM_MODE=mock để chạy giả lập."
            )
        return self.config.api_key


class OpenAIAdapter(_BaseAdapter):
    """
    OpenAI và mọi endpoint tương thích (OpenRouter, Groq, DeepSeek, Ollama, LM Studio).
    Đổi endpoint bằng biến LLM_BASE_URL.
    """

    name = "openai"

    def __init__(self, config: LLMConfig):
        super().__init__(config)
        # Model mới dùng 'max_completion_tokens', model cũ dùng 'max_tokens'.
        # Nếu bị từ chối, tự đổi sang tên còn lại (xem chat()).
        self._max_tokens_field = "max_completion_tokens"

    def build_request(self, *, model, prompt, system, json_mode, temperature, max_tokens):
        messages: List[Dict[str, str]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})

        payload: Dict[str, Any] = {"model": model, "messages": messages}
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        if temperature is not None:
            payload["temperature"] = temperature
        if max_tokens:
            payload[self._max_tokens_field] = max_tokens

        headers = {
            "Authorization": f"Bearer {self._require_key()}",
            "Content-Type": "application/json",
        }
        return f"{self.config.base_url}/chat/completions", headers, payload

    def chat(self, **kwargs):
        try:
            return super().chat(**kwargs)
        except LLMResponseError as exc:
            # Một số model chỉ nhận 'max_tokens', số khác chỉ nhận 'max_completion_tokens'
            if "max_tokens" in str(exc) or "max_completion_tokens" in str(exc):
                self._max_tokens_field = (
                    "max_tokens" if self._max_tokens_field == "max_completion_tokens"
                    else "max_completion_tokens"
                )
                if self.config.verbose:
                    safe_print(f"  [LLM] Đổi tham số giới hạn token sang '{self._max_tokens_field}' và thử lại")
                return super().chat(**kwargs)
            raise

    def parse_response(self, data):
        try:
            text = data["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMResponseError(f"openai: không đọc được nội dung trả về: {str(data)[:300]}") from exc
        usage = data.get("usage") or {}
        return text, int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0)


class AnthropicAdapter(_BaseAdapter):
    """Claude — endpoint /v1/messages. `max_tokens` là tham số bắt buộc."""

    name = "anthropic"
    DEFAULT_MAX_TOKENS = 4096

    def build_request(self, *, model, prompt, system, json_mode, temperature, max_tokens):
        messages: List[Dict[str, Any]] = [{"role": "user", "content": prompt}]
        system_text = system or ""

        if json_mode:
            system_text = (system_text + "\n\nChỉ trả về đúng một object JSON hợp lệ, "
                                         "không thêm lời giải thích hay dấu ``` nào.").strip()
            # Mồi sẵn dấu '{' để Claude buộc phải viết tiếp JSON
            messages.append({"role": "assistant", "content": "{"})

        payload: Dict[str, Any] = {
            "model": model,
            "max_tokens": max_tokens or self.DEFAULT_MAX_TOKENS,
            "messages": messages,
        }
        if system_text:
            payload["system"] = system_text
        if temperature is not None:
            payload["temperature"] = temperature

        headers = {
            "x-api-key": self._require_key(),
            "anthropic-version": "2023-06-01",
            "Content-Type": "application/json",
        }
        self._json_mode = json_mode
        return f"{self.config.base_url}/messages", headers, payload

    def parse_response(self, data):
        blocks = data.get("content") or []
        text = "".join(b.get("text", "") for b in blocks if isinstance(b, dict))
        if getattr(self, "_json_mode", False) and text and not text.lstrip().startswith("{"):
            text = "{" + text  # Bù lại dấu '{' đã mồi ở request
        usage = data.get("usage") or {}
        return text, int(usage.get("input_tokens") or 0), int(usage.get("output_tokens") or 0)


class GeminiAdapter(_BaseAdapter):
    """Google Gemini — endpoint generateContent."""

    name = "gemini"

    def build_request(self, *, model, prompt, system, json_mode, temperature, max_tokens):
        payload: Dict[str, Any] = {"contents": [{"role": "user", "parts": [{"text": prompt}]}]}
        if system:
            payload["systemInstruction"] = {"parts": [{"text": system}]}

        gen_config: Dict[str, Any] = {}
        if temperature is not None:
            gen_config["temperature"] = temperature
        if max_tokens:
            gen_config["maxOutputTokens"] = max_tokens
        if json_mode:
            gen_config["responseMimeType"] = "application/json"
        if gen_config:
            payload["generationConfig"] = gen_config

        key = self._require_key()
        url = f"{self.config.base_url}/models/{model}:generateContent"
        headers = {"Content-Type": "application/json", "x-goog-api-key": key}
        return url, headers, payload

    def parse_response(self, data):
        candidates = data.get("candidates") or []
        if not candidates:
            reason = (data.get("promptFeedback") or {}).get("blockReason", "không rõ")
            raise LLMResponseError(f"gemini: không có kết quả (lý do: {reason})")
        parts = ((candidates[0].get("content") or {}).get("parts")) or []
        text = "".join(p.get("text", "") for p in parts if isinstance(p, dict))
        usage = data.get("usageMetadata") or {}
        return (
            text,
            int(usage.get("promptTokenCount") or 0),
            int(usage.get("candidatesTokenCount") or 0),
        )


_ADAPTERS = {
    "openai": OpenAIAdapter,
    "openai_compatible": OpenAIAdapter,
    "anthropic": AnthropicAdapter,
    "gemini": GeminiAdapter,
}


# ============================================================
# 5. TIỆN ÍCH PARSE JSON
# ============================================================

_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$", re.IGNORECASE)


def _strip_code_fence(text: str) -> str:
    """Bỏ khối ``` mà LLM hay bọc quanh JSON."""
    cleaned = _FENCE_RE.sub("", text.strip())
    return cleaned.strip()


def _parse_json_loose(text: str) -> Any:
    """
    Parse JSON chịu lỗi: thử trực tiếp, bỏ dấu ```, rồi cắt từ '{' (hoặc '[')
    đầu tiên tới dấu đóng cuối cùng.
    """
    if text is None:
        raise LLMResponseError("Không có nội dung để parse JSON")

    for candidate in (text, _strip_code_fence(text)):
        try:
            return json.loads(candidate)
        except (json.JSONDecodeError, TypeError):
            pass

    cleaned = _strip_code_fence(text)
    for open_ch, close_ch in (("{", "}"), ("[", "]")):
        start, end = cleaned.find(open_ch), cleaned.rfind(close_ch)
        if start != -1 and end > start:
            try:
                return json.loads(cleaned[start:end + 1])
            except json.JSONDecodeError:
                continue

    raise LLMResponseError(f"LLM không trả về JSON hợp lệ. Nội dung nhận được: {text[:300]}")


# ============================================================
# 6. LLM PROVIDER
# ============================================================

class LLMProvider:
    """
    Cổng duy nhất để gọi LLM trong Module 1.

    Args:
        config: cấu hình; để trống thì đọc từ biến môi trường / module_1/.env
        ledger: sổ chi phí; để trống thì tạo sổ mới cho provider này
    """

    def __init__(self, config: Optional[LLMConfig] = None, ledger: Optional[UsageLedger] = None):
        self.config = config or LLMConfig.from_env()
        self.ledger = ledger or UsageLedger(label="llm")
        self._adapter: Optional[_BaseAdapter] = None

        if self.config.mode == "live" and not self.config.api_key and self.config.provider != "openai_compatible":
            raise LLMAuthError(
                "LLM_MODE=live nhưng chưa có API key. "
                "Đặt LLM_API_KEY trong module_1/.env, hoặc chuyển LLM_MODE=mock."
            )

    # ---------- thuộc tính ----------

    @property
    def is_mock(self) -> bool:
        return self.config.mode == "mock"

    @property
    def adapter(self) -> _BaseAdapter:
        if self._adapter is None:
            self._adapter = _ADAPTERS[self.config.provider](self.config)
        return self._adapter

    # ---------- API chính ----------

    def complete(
        self,
        prompt: str,
        tier: str = "cheap",
        *,
        system: Optional[str] = None,
        json_schema: Optional[Dict[str, Any]] = None,
        agent: str = "unknown",
        purpose: str = "",
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        mock_response: Optional[Any] = None,
    ) -> LLMResponse:
        """
        Gọi LLM một lần và ghi chi phí vào sổ.

        Args:
            prompt:        nội dung yêu cầu
            tier:          "cheap" (trích xuất/phân loại/tóm tắt) | "strong" (tổng hợp cuối)
            system:        chỉ dẫn hệ thống (vai của agent)
            json_schema:   nếu có, bắt LLM trả JSON; ở chế độ mock dùng schema này để sinh dữ liệu mẫu
            agent:         tên sub-agent gọi (để biết tiền tiêu vào đâu)
            purpose:       mô tả ngắn mục đích lời gọi, ghi vào sổ
            mock_response: dữ liệu giả lập chỉ định sẵn (ưu tiên hơn sinh theo schema)

        Returns:
            LLMResponse — dùng `.text`, `.json()`, `.usage`; hoặc `text, usage = res`
        """
        if tier not in TIERS:
            raise LLMError(f"tier='{tier}' không hợp lệ. Chỉ nhận {TIERS}.")

        model = self.config.model_for(tier)
        json_mode = json_schema is not None
        prompt_for_llm = prompt
        if json_mode:
            prompt_for_llm = self._append_schema_instruction(prompt, json_schema)

        started = time.perf_counter()

        if self.is_mock:
            text, prompt_tokens, completion_tokens, raw = self._mock_call(
                prompt_for_llm, system, json_schema, mock_response, agent
            )
        else:
            text, prompt_tokens, completion_tokens, raw = self.adapter.chat(
                model=model,
                prompt=prompt_for_llm,
                system=system,
                json_mode=json_mode,
                temperature=temperature if temperature is not None else self.config.temperature,
                max_tokens=max_tokens or self.config.max_tokens,
            )
            # Có nhà cung cấp không trả usage → ước lượng để sổ không bị trống
            if prompt_tokens == 0:
                prompt_tokens = estimate_tokens((system or "") + prompt_for_llm)
            if completion_tokens == 0:
                completion_tokens = estimate_tokens(text)

        latency = time.perf_counter() - started
        projected_cost, price_estimated = estimate_cost_usd(model, prompt_tokens, completion_tokens)

        usage = self.ledger.record(LLMUsage(
            model=model,
            tier=tier,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            cost_usd=0.0 if self.is_mock else projected_cost,
            projected_cost_usd=projected_cost,
            latency_s=round(latency, 3),
            mode=self.config.mode,
            agent=agent,
            purpose=purpose,
            price_estimated=price_estimated,
        ))

        if self.config.verbose:
            safe_print(f"  [LLM] {usage}")

        data = _parse_json_loose(text) if json_mode else None
        return LLMResponse(text=text, usage=usage, data=data, raw=raw)

    def complete_json(
        self,
        prompt: str,
        json_schema: Dict[str, Any],
        tier: str = "cheap",
        **kwargs: Any,
    ) -> Any:
        """Như `complete` nhưng trả về luôn dữ liệu JSON đã parse."""
        return self.complete(prompt, tier, json_schema=json_schema, **kwargs).json()

    # ---------- nội bộ ----------

    def _mock_call(
        self,
        prompt: str,
        system: Optional[str],
        json_schema: Optional[Dict[str, Any]],
        mock_response: Optional[Any],
        agent: str,
    ) -> Tuple[str, int, int, Dict[str, Any]]:
        """Sinh phản hồi giả lập, không gọi mạng, không tốn tiền."""
        if mock_response is not None:
            text = (mock_response if isinstance(mock_response, str)
                    else json.dumps(mock_response, ensure_ascii=False, indent=2))
        elif json_schema is not None:
            text = mock_json_text(json_schema, seed=f"{agent}|{prompt[:200]}")
        else:
            text = mock_text(prompt, system)

        return (
            text,
            estimate_tokens((system or "") + prompt),
            estimate_tokens(text),
            {"mock": True, "agent": agent},
        )

    @staticmethod
    def _append_schema_instruction(prompt: str, json_schema: Optional[Dict[str, Any]]) -> str:
        """Nhúng schema vào prompt để model biết đúng khuôn dạng cần trả."""
        if not json_schema:
            return prompt
        schema_text = json.dumps(json_schema, ensure_ascii=False, indent=2)
        return (
            f"{prompt}\n\n"
            f"--- ĐỊNH DẠNG BẮT BUỘC ---\n"
            f"Chỉ trả về một object JSON hợp lệ theo schema sau, không kèm lời dẫn:\n"
            f"{schema_text}"
        )

    # ---------- tiện ích ----------

    def cost_report(self, include_records: bool = False) -> Dict[str, Any]:
        """Số liệu chi phí để nhúng vào `brief.v1.metadata`."""
        report = self.ledger.as_dict(include_records=include_records)
        report.update({
            "llm_mode": self.config.mode,
            "llm_provider": self.config.provider,
            "model_cheap": self.config.model_cheap,
            "model_strong": self.config.model_strong,
        })
        return report

    def __repr__(self) -> str:
        return (f"LLMProvider(mode={self.config.mode}, provider={self.config.provider}, "
                f"cheap={self.config.model_cheap}, strong={self.config.model_strong}, "
                f"calls={self.ledger.calls}, cost=${self.ledger.cost_usd:.6f})")


# ============================================================
# 7. PROVIDER DÙNG CHUNG (singleton)
# ============================================================

_provider_lock = threading.Lock()
_shared_provider: Optional[LLMProvider] = None


def get_provider(reload: bool = False) -> LLMProvider:
    """
    Lấy provider dùng chung cho cả tiến trình.

    Các sub-agent nên **nhận provider qua tham số** để mỗi request có sổ chi phí riêng.
    Hàm này chỉ tiện cho script thử nghiệm và cho `main.py`.
    """
    global _shared_provider
    with _provider_lock:
        if _shared_provider is None or reload:
            _shared_provider = LLMProvider()
        return _shared_provider


# ============================================================
# 8. TỰ KIỂM TRA:  python -m module_1.llm.provider
# ============================================================

def _self_test() -> int:
    enable_utf8_console()
    print("=" * 70)
    print("B0.1 — Kiểm tra tầng LLM (phân tầng mô hình + đếm chi phí)")
    print("=" * 70)

    config = LLMConfig.from_env()
    print(config.describe())
    print()

    llm = LLMProvider(config=config)

    # --- Phép thử 1: gọi lấy văn bản ở tier cheap ---
    print("[1] complete(\"xin chào\", tier=\"cheap\")")
    text, usage = llm.complete("xin chào", tier="cheap", agent="self_test", purpose="smoke test")
    print(f"    text   : {text[:120].replace(chr(10), ' ')}")
    print(f"    tokens : {usage.prompt_tokens} vào + {usage.completion_tokens} ra")
    print(f"    chi phí: ${usage.cost_usd:.6f} (dự kiến nếu live: ${usage.projected_cost_usd:.6f})")
    assert text, "Phải có nội dung trả về"
    print("    -> OK\n")

    # --- Phép thử 2: bắt buộc JSON theo schema, tier strong ---
    print("[2] complete_json(..., tier=\"strong\") với schema pain_points")
    schema = {
        "type": "object",
        "properties": {
            "pain_points": {
                "type": "array",
                "minItems": 2,
                "items": {
                    "type": "object",
                    "properties": {
                        "text": {"type": "string", "description": "pain point của người dùng"},
                        "type": {"type": "string", "enum": ["pain", "desire", "objection"]},
                        "evidence_ids": {"type": "array", "items": {"type": "string"}},
                        "severity": {"type": "number"},
                    },
                },
            },
            "summary": {"type": "string"},
        },
    }
    data = llm.complete_json(
        "Phân tích pain point từ các review sau: 'ngồi lâu đau lưng', 'giao hàng chậm'",
        schema, tier="strong", agent="self_test", purpose="json schema test",
    )
    print("    JSON nhận được:")
    print("    " + json.dumps(data, ensure_ascii=False)[:400])
    assert isinstance(data, dict) and "pain_points" in data, "JSON phải đúng schema"
    assert isinstance(data["pain_points"], list) and len(data["pain_points"]) >= 2
    assert data["pain_points"][0]["type"] in ("pain", "desire", "objection")
    print("    -> OK (đúng schema)\n")

    # --- Phép thử 3: mock_response chỉ định sẵn ---
    # `mock_response` chỉ có tác dụng ở chế độ mock (ở chế độ live thì phải gọi API
    # thật, không được trả fixture). Nên phép thử này dùng provider mock riêng,
    # để chạy đúng bất kể .env đang đặt LLM_MODE là gì.
    print("[3] mock_response chỉ định sẵn (luôn kiểm tra trên provider mock riêng)")
    mock_llm = LLMProvider(config=LLMConfig(mode="mock", provider=config.provider, verbose=False))
    res = mock_llm.complete(
        "bất kỳ", tier="cheap", agent="self_test",
        json_schema={"type": "object"}, mock_response={"ket_qua": "fixture"},
    )
    assert res.json() == {"ket_qua": "fixture"}
    assert mock_llm.ledger.cost_usd == 0.0, "chế độ mock không được tính tiền"
    if not llm.is_mock:
        live_res = llm.complete(
            "Tra loi dung mot tu: OK", tier="cheap", agent="self_test",
            mock_response={"ket_qua": "fixture"},
        )
        assert "fixture" not in live_res.text, \
            "ở chế độ live, mock_response PHẢI bị bỏ qua và gọi API thật"
        print(f"    live bỏ qua fixture, API thật trả: \"{live_res.text.strip()[:40]}\"")
    print("    -> OK\n")

    # --- Phép thử 4: chặn tier sai ---
    print("[4] tier không hợp lệ phải báo lỗi")
    try:
        llm.complete("x", tier="super")
        print("    -> SAI: lẽ ra phải báo lỗi")
        return 1
    except LLMError as exc:
        print(f"    -> OK ({exc})\n")

    # --- Sổ chi phí ---
    print(llm.ledger.summary())
    print()
    print("Số liệu nhúng vào brief.v1.metadata:")
    print(json.dumps(llm.cost_report(), ensure_ascii=False, indent=2))
    print()
    print("=" * 70)
    print(f"TẤT CẢ PHÉP THỬ ĐẠT — chế độ: {config.mode}")
    if config.mode == "mock":
        print("Để chạy thật: sửa module_1/.env → LLM_MODE=live và điền LLM_API_KEY")
    print("=" * 70)
    return 0


if __name__ == "__main__":
    sys.exit(_self_test())
