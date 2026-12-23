"""AI client interface + Gemini implementation (the original's model, JSON mode). NOT exercised against the live service in the
build sandbox (no network/API key) - the batch logic is proven with a scripted fake client."""
from __future__ import annotations

import json
import re
import os
from dataclasses import dataclass
from typing import Protocol

from ..core.errors import RateLimitError, TransientProviderError


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0


class LLMOutputError(Exception):
    """The model answered but not with usable JSON. Tokens were still spent: `usage` carries them."""

    def __init__(self, message: str, usage: Usage | None = None):
        super().__init__(message)
        self.usage = usage or Usage()


class LLM(Protocol):
    model: str

    def generate_json(self, prompt: str, max_output_tokens: int) -> tuple[dict, Usage]: ...


def map_llm_exception(exc: Exception) -> Exception:
    name, msg = type(exc).__name__.lower(), str(exc).lower()
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if code == 429 or "resource_exhausted" in msg or "429" in msg or "quota" in msg or "rate limit" in msg or "ratelimit" in name:
        return RateLimitError(str(exc))
    return TransientProviderError(f"{type(exc).__name__}: {exc}")


def parse_model_json(text: str):
    """json.loads that also accepts what models commonly produce: code fences, trailing commas, raw line breaks inside strings."""
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", (text or "").strip())
    try:
        return json.loads(t, strict=False)
    except json.JSONDecodeError:
        return json.loads(re.sub(r",\s*([}\]])", r"\1", t), strict=False)


def was_cut_off(response) -> bool:
    try:
        return "MAX_TOKENS" in str(response.candidates[0].finish_reason).upper()
    except Exception:
        return False


class GeminiClient:
    def __init__(self, api_key: str | None = None, model: str = "gemini-3.5-flash-lite"):
        self.api_key, self.model, self._client = api_key or os.environ.get("GEMINI_API_KEY"), model, None
        if not self.api_key:
            raise ValueError("GEMINI_API_KEY is not set")

    def generate_json(self, prompt: str, max_output_tokens: int) -> tuple[dict, Usage]:
        from google import genai
        from google.genai import types
        if self._client is None:
            self._client = genai.Client(api_key=self.api_key)
        total_in = total_out = 0
        last = None
        for limit in (max_output_tokens, min(max_output_tokens * 4, 16384)):      # a cut-off answer is retried once with a bigger limit
            try:
                r = self._client.models.generate_content(
                    model=self.model, contents=prompt,
                    config=types.GenerateContentConfig(response_mime_type="application/json", max_output_tokens=limit))
            except Exception as exc:
                raise map_llm_exception(exc) from exc
            um = getattr(r, "usage_metadata", None)
            total_in += int(getattr(um, "prompt_token_count", 0) or 0)
            # the model's internal "thinking" tokens are billed and count against the limit, so they count against our daily budget too
            total_out += int((getattr(um, "candidates_token_count", 0) or 0) + (getattr(um, "thoughts_token_count", 0) or 0))
            usage = Usage(total_in, total_out)
            try:
                data = parse_model_json(r.text)
            except Exception as exc:
                last = LLMOutputError(f"the answer was cut off at the output limit ({limit} tokens)" if was_cut_off(r) else f"invalid JSON from model: {exc}", usage)
                continue
            if not isinstance(data, dict):
                raise LLMOutputError("model returned JSON that is not an object", usage)
            return data, usage
        raise last
