"""Google Gemini LLM provider - `type='llm'` (AC-BI-02).

Structured output = `generationConfig.responseSchema` + a JSON response mime
type. Gemini accepts only a SUBSET of JSON Schema (no `additionalProperties`,
no `$schema`, no `oneOf`…), so the adapter down-converts the schema here -
callers pass ordinary JSON Schema and never learn about this (AC-BI-01).

The API key rides as a header (`x-goog-api-key`), never in the query string:
URLs land in logs and proxies, headers don't.
"""
import base64
import binascii
import json
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

from app.integrations.base import ImageResult, LLMError, LLMResult, ModelOption
from app.integrations.llm_base import (
    DEFAULT_MAX_TOKENS,
    LLM_LIST_TIMEOUT_SECONDS,
    LLM_TIMEOUT_SECONDS,
    LLMProviderBase,
    _http_json,
    require_key,
    sorted_models,
)

API_BASE = "https://generativelanguage.googleapis.com/v1beta"
# JSON Schema keys Gemini's responseSchema dialect accepts.
_ALLOWED_SCHEMA_KEYS = {
    "type", "format", "description", "nullable", "enum",
    "items", "properties", "required", "maxItems", "minItems",
}
# Gemini's thinking controls are model-specific. Keep this deliberately narrow:
# this is the only model for which the platform has live-verified that disabling
# thinking is both accepted and needed for reliable structured extraction.
_THINKING_BUDGET_ZERO_MODELS = {"gemini-2.5-flash"}
# A 2K picture is a few MB; base64 adds a third. Anything longer is dropped while it streams.
IMAGE_ANSWER_MAX_BYTES = 40 * 1024 * 1024
# Tests put a fake transport here.
TRANSPORT = None


def _image_call(url: str, headers: Dict[str, str], body: Dict[str, Any]) -> Dict[str, Any]:
    """One POST, no retry, no redirect, read under a byte limit and a total time limit. The error text is
    ours alone: a vendor error body can repeat what was sent."""
    import httpx  # noqa: PLC0415 - as llm_base._http_json

    deadline = time.monotonic() + LLM_TIMEOUT_SECONDS
    raw = bytearray()
    try:
        with httpx.Client(transport=TRANSPORT, timeout=LLM_TIMEOUT_SECONDS, follow_redirects=False) as client:
            # Not compressed, so the byte limit counts what really lands in memory.
            with client.stream("POST", url, headers={**headers, "accept-encoding": "identity"}, json=body) as response:
                status = response.status_code
                if status == 200:
                    for chunk in response.iter_bytes():
                        raw.extend(chunk)
                        if len(raw) > IMAGE_ANSWER_MAX_BYTES:
                            raise LLMError("The provider's answer is too large.")
                        if time.monotonic() > deadline:
                            raise LLMError("The provider took too long.")
    except LLMError:
        raise
    except Exception as exc:  # noqa: BLE001 - any transport failure
        raise LLMError(f"Could not reach the provider ({type(exc).__name__}).") from None
    if status != 200:
        raise LLMError(f"The provider returned HTTP {status}.")
    try:
        payload = json.loads(raw)
    except ValueError:
        payload = None
    if not isinstance(payload, dict):
        raise LLMError("The provider returned a non-JSON response.")
    return payload


def _count(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def _headers(api_key: str) -> Dict[str, str]:
    return {"x-goog-api-key": api_key, "content-type": "application/json"}


def to_gemini_schema(schema: Any) -> Any:
    """Down-convert JSON Schema to Gemini's accepted subset.

    Unsupported keywords are DROPPED rather than rejected: the schema is a
    shaping hint, and our own `form_engine` validation remains the authority
    (D22-A). Dropping keeps a perfectly reasonable caller schema working
    instead of failing the whole call over an `additionalProperties: false`.
    """
    if isinstance(schema, list):
        return [to_gemini_schema(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    out: Dict[str, Any] = {}
    for key, value in schema.items():
        if key not in _ALLOWED_SCHEMA_KEYS:
            continue
        if key == "properties" and isinstance(value, dict):
            out[key] = {k: to_gemini_schema(v) for k, v in value.items()}
        elif key == "items":
            out[key] = to_gemini_schema(value)
        else:
            out[key] = value
    return out


class GeminiProvider(LLMProviderBase):
    provider = "gemini"
    title = "Google Gemini"
    description = (
        "Use Gemini models for AI features - grilling, drafting and structured "
        "extraction. Bring your own API key from Google AI Studio."
    )
    icon = "gem"

    static_models = [
        ModelOption(id="gemini-2.5-pro", label="Gemini 2.5 Pro"),
        ModelOption(id="gemini-2.5-flash", label="Gemini 2.5 Flash"),
        ModelOption(id="gemini-2.0-flash", label="Gemini 2.0 Flash"),
    ]

    def models(self, config: Dict[str, Any], credentials: Dict[str, Any]) -> List[ModelOption]:
        payload = _http_json(
            "GET",
            f"{API_BASE}/models?pageSize=200",
            headers=_headers(require_key(credentials)),
            timeout=LLM_LIST_TIMEOUT_SECONDS,
        )
        options: List[ModelOption] = []
        for row in payload.get("models", []):
            name = str(row.get("name", ""))
            # Only chat-capable models - the picker never offers a model that
            # would fail at run time (foolproof-UI).
            if "generateContent" not in (row.get("supportedGenerationMethods") or []):
                continue
            model_id = name.split("/", 1)[1] if "/" in name else name
            if not model_id:
                continue
            options.append(
                ModelOption(id=model_id, label=str(row.get("displayName") or model_id))
            )
        # Gemini's catalog carries no timestamps - keep the API's own ordering.
        return sorted_models(options)

    def complete(
        self,
        config: Dict[str, Any],
        credentials: Dict[str, Any],
        *,
        model: str,
        system: str,
        messages: List[Dict[str, str]],
        output_schema: Optional[Dict[str, Any]] = None,
        temperature: float = 0,
    ) -> LLMResult:
        generation: Dict[str, Any] = {
            "temperature": temperature,
            "maxOutputTokens": DEFAULT_MAX_TOKENS,
        }
        if output_schema is not None:
            generation["responseMimeType"] = "application/json"
            generation["responseSchema"] = to_gemini_schema(output_schema)
            # CRITICAL (live-verified): gemini-2.5-flash with thinking ON runs
            # away on structured extraction - it restates the transcript as
            # "thoughts" until it hits maxOutputTokens, returns finishReason=
            # MAX_TOKENS and a TRUNCATED JSON fragment. Disabling thinking on
            # that model yields a clean STOP + valid JSON in ~a hundred tokens.
            # Do not send this model-specific field to unknown/newer models:
            # gemini-3.6-flash rejects it as INVALID_ARGUMENT.
            if model in _THINKING_BUDGET_ZERO_MODELS:
                generation["thinkingConfig"] = {"thinkingBudget": 0}

        body: Dict[str, Any] = {
            "contents": [
                {
                    # Gemini names the assistant role "model".
                    "role": "model" if m["role"] == "assistant" else "user",
                    "parts": [{"text": m["content"]}],
                }
                for m in messages
            ],
            "generationConfig": generation,
        }
        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}

        payload = _http_json(
            "POST",
            f"{API_BASE}/models/{model}:generateContent",
            headers=_headers(require_key(credentials)),
            json_body=body,
            timeout=LLM_TIMEOUT_SECONDS,
        )

        usage = payload.get("usageMetadata") or {}
        tokens_in = int(usage.get("promptTokenCount") or 0)
        tokens_out = int(usage.get("candidatesTokenCount") or 0)
        candidates = payload.get("candidates") or []
        if not candidates:
            raise LLMError("The model returned no completion.")
        parts = (candidates[0].get("content") or {}).get("parts") or []
        content = "".join(p.get("text", "") for p in parts)
        finish_reason = candidates[0].get("finishReason")

        if output_schema is not None:
            # A truncated response is NEVER valid structured output - refuse it
            # cleanly rather than blind-`json.loads`-ing a fragment (which would
            # 500 on a parse crash or, worse, parse a partial object). The grill's
            # `_complete_traced` turns this LLMError into an `error` trace.
            if finish_reason == "MAX_TOKENS":
                raise LLMError(
                    "The model's structured response was cut off at the token "
                    "limit - try again."
                )
            try:
                structured = json.loads(content)
            except ValueError as exc:
                raise LLMError("The model returned a malformed structured result.") from exc
            if not isinstance(structured, dict):
                raise LLMError("The model returned a malformed structured result.")
            return LLMResult(
                structured=structured,
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                model=model,
                finish_reason=finish_reason,
            )

        return LLMResult(
            text=content,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            model=model,
            finish_reason=finish_reason,
        )

    def generate_image(
        self,
        credentials: Dict[str, Any],
        *,
        model: str,
        prompt: str,
        images: Sequence[Tuple[str, bytes]],
        aspect_ratio: str,
        size: str,
    ) -> ImageResult:
        """One picture from a prompt and input pictures (``(mime, bytes)``). Exactly one call. Only a picture
        inside the answer counts: an address in it is never fetched."""
        parts: List[Dict[str, Any]] = [{"text": prompt}]
        parts += [{"inlineData": {"mimeType": m, "data": base64.b64encode(d).decode("ascii")}} for m, d in images]
        payload = _image_call(
            f"{API_BASE}/models/{model}:generateContent",
            _headers(require_key(credentials)),
            {
                "contents": [{"role": "user", "parts": parts}],
                "generationConfig": {
                    "responseModalities": ["IMAGE"],
                    "imageConfig": {"aspectRatio": aspect_ratio, "imageSize": size},
                },
            },
        )
        try:
            answer = payload["candidates"][0]["content"]["parts"]
            found = [p["inlineData"]["data"] for p in answer if p.get("inlineData") and not p.get("thought")]
            data = base64.b64decode(found[-1], validate=True)
        except (KeyError, IndexError, TypeError, AttributeError, ValueError, binascii.Error):
            raise LLMError("The model returned no picture.") from None

        usage = payload.get("usageMetadata")
        usage = usage if isinstance(usage, dict) else {}
        out = _count(usage.get("candidatesTokenCount"))
        details = [d for d in usage.get("candidatesTokensDetails") or [] if isinstance(d, dict)]
        image = sum(_count(d.get("tokenCount")) for d in details if d.get("modality") == "IMAGE") or out
        return ImageResult(
            data=data,
            tokens_in=_count(usage.get("promptTokenCount")),
            image_tokens=image,
            other_tokens=max(0, out - image) + _count(usage.get("thoughtsTokenCount")),
        )
