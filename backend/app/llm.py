"""Small LLM tool-calling adapter supporting Groq (default) and Gemini.

No agent framework is used — this module performs one structured model call per
step and returns text, tool calls, token usage, and estimated cost.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any

import httpx

from app.config import get_settings

logger = logging.getLogger("uvicorn.error")

FRIENDLY_RATE_LIMIT_MSG = (
    "Genie is temporarily busy right now (rate limit reached). "
    "Please wait a few seconds and try again."
)

# Estimated USD per 1M tokens (list rates for eval cost reporting; free tier is $0 billed).
_MODEL_PRICING_PER_1M: dict[str, tuple[float, float]] = {
    "openai/gpt-oss-120b": (0.15, 0.75),
    "openai/gpt-oss-20b": (0.075, 0.30),
    "qwen/qwen3.8-27b": (0.29, 0.59),
    "llama-3.3-70b-versatile": (0.59, 0.79),
    "gemini-2.5-flash": (0.30, 2.50),
    "gemini-2.5-flash-lite": (0.10, 0.40),
    "gemini-2.0-flash": (0.10, 0.40),
    "gemini-3-flash-preview": (0.50, 3.00),
    "gemini-flash-latest": (0.30, 2.50),
}

_RETRY_IN_RE = re.compile(r"try again in\s+([0-9]+(?:\.[0-9]+)?)\s*(ms|s|m)", re.IGNORECASE)
_DURATION_TOKEN_RE = re.compile(r"([0-9]+(?:\.[0-9]+)?)(ms|s|m)", re.IGNORECASE)


@dataclass(frozen=True)
class ToolCall:
    name: str
    arguments: dict[str, Any]
    id: str = ""
    thought_signature: str | None = None


@dataclass
class LLMUsage:
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0

    def add(self, other: LLMUsage) -> None:
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.cost_usd += other.cost_usd


@dataclass
class LLMResponse:
    text: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    usage: LLMUsage = field(default_factory=LLMUsage)
    raw_model_parts: list[dict[str, Any]] = field(default_factory=list)


class LLMError(RuntimeError):
    """Raised when the LLM provider returns an unrecoverable error."""

    def __init__(self, message: str, *, status_code: int | None = None, user_message: str | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.user_message = user_message or "Genie ran into a temporary AI error. Please try again."


class RateLimitError(LLMError):
    """Raised when provider rate limits (HTTP 429) remain exhausted after retries."""

    def __init__(self, message: str = FRIENDLY_RATE_LIMIT_MSG) -> None:
        super().__init__(message, status_code=429, user_message=FRIENDLY_RATE_LIMIT_MSG)


def estimate_cost_usd(model: str, input_tokens: int, output_tokens: int) -> float:
    in_rate, out_rate = _MODEL_PRICING_PER_1M.get(model, (0.15, 0.75))
    return (input_tokens * in_rate + output_tokens * out_rate) / 1_000_000.0


def _parse_retry_delay_seconds(resp: httpx.Response, attempt: int, max_delay: float = 30.0) -> float:
    """Compute a smart backoff delay from Retry-After, Groq reset headers, or error text."""
    retry_after = resp.headers.get("Retry-After") or resp.headers.get("retry-after")
    if retry_after:
        try:
            return min(max(float(retry_after.strip()) + 0.5, 1.0), max_delay)
        except ValueError:
            pass

    reset_tokens = resp.headers.get("x-ratelimit-reset-tokens")
    if reset_tokens:
        total = 0.0
        for num, unit in _DURATION_TOKEN_RE.findall(reset_tokens):
            val = float(num)
            if unit.lower() == "ms":
                total += val / 1000.0
            elif unit.lower() == "m":
                total += val * 60.0
            else:
                total += val
        if total > 0:
            return min(max(total + 0.8, 1.0), max_delay)

    match = _RETRY_IN_RE.search(resp.text or "")
    if match:
        val = float(match.group(1))
        unit = match.group(2).lower()
        secs = val / 1000.0 if unit == "ms" else (val * 60.0 if unit == "m" else val)
        return min(max(secs + 0.8, 1.0), max_delay)

    return min(2.5 * (2 ** attempt), max_delay)


def _strip_none_deep(obj: Any) -> Any:
    """Remove null values and tighten payloads so tool responses stay within TPM limits."""
    if isinstance(obj, dict):
        return {k: _strip_none_deep(v) for k, v in obj.items() if v is not None}
    if isinstance(obj, list):
        return [_strip_none_deep(v) for v in obj]
    return obj


def sanitize_schema_for_gemini(schema: dict[str, Any] | None) -> dict[str, Any]:
    """Convert MCP/Pydantic JSON Schema into a Gemini-compatible OpenAPI Schema subset."""
    if not isinstance(schema, dict):
        return {"type": "OBJECT", "properties": {}}

    def _convert(node: Any) -> dict[str, Any]:
        if not isinstance(node, dict):
            return {"type": "STRING"}

        if "anyOf" in node and isinstance(node["anyOf"], list):
            non_null = [
                opt for opt in node["anyOf"] if isinstance(opt, dict) and opt.get("type") != "null"
            ]
            has_null = len(non_null) < len(node["anyOf"])
            base = _convert(non_null[0]) if non_null else {"type": "STRING"}
            if has_null:
                base["nullable"] = True
            if "description" in node and "description" not in base:
                base["description"] = str(node["description"])
            return base

        raw_type = node.get("type", "object")
        if isinstance(raw_type, list):
            non_null_types = [t for t in raw_type if t != "null"]
            has_null = "null" in raw_type
            raw_type = non_null_types[0] if non_null_types else "string"
        else:
            has_null = False

        type_map = {
            "object": "OBJECT",
            "string": "STRING",
            "integer": "INTEGER",
            "number": "NUMBER",
            "boolean": "BOOLEAN",
            "array": "ARRAY",
        }
        g_type = type_map.get(str(raw_type).lower(), "STRING")
        out: dict[str, Any] = {"type": g_type}
        if has_null:
            out["nullable"] = True
        if "description" in node and node["description"]:
            out["description"] = str(node["description"])
        if "enum" in node and isinstance(node["enum"], list):
            out["enum"] = node["enum"]

        if g_type == "OBJECT":
            props = node.get("properties")
            if isinstance(props, dict) and props:
                out["properties"] = {k: _convert(v) for k, v in props.items()}
                req = node.get("required")
                if isinstance(req, list):
                    valid_req = [r for r in req if r in out["properties"]]
                    if valid_req:
                        out["required"] = valid_req
        elif g_type == "ARRAY":
            items = node.get("items")
            out["items"] = _convert(items) if isinstance(items, dict) else {"type": "STRING"}

        return out

    converted = _convert(schema)
    if converted.get("type") != "OBJECT":
        return {"type": "OBJECT", "properties": {}}
    converted.setdefault("properties", {})
    return converted


def _sanitize_schema_for_openai(schema: dict[str, Any] | None) -> dict[str, Any]:
    """Ensure tool schema is clean JSON Schema accepted by Groq/OpenAI-compatible models."""
    if not isinstance(schema, dict):
        return {"type": "object", "properties": {}}

    def _clean(node: Any) -> Any:
        if isinstance(node, dict):
            cleaned: dict[str, Any] = {}
            for k, v in node.items():
                if k in {"title", "$defs"}:
                    continue
                cleaned[k] = _clean(v)
            return cleaned
        if isinstance(node, list):
            return [_clean(i) for i in node]
        return node

    out = _clean(schema)
    if out.get("type") != "object":
        return {"type": "object", "properties": {}}
    out.setdefault("properties", {})
    return out


def _contents_to_openai_messages(
    system_prompt: str, contents: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Translate internal multi-turn contents (text, functionCall, functionResponse) to OpenAI format."""
    messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
    call_counter = 0

    for turn in contents:
        role = turn.get("role")
        parts = turn.get("parts") or []

        if role == "model":
            texts = [str(p["text"]) for p in parts if "text" in p and p["text"] is not None]
            fc_parts = [p["functionCall"] for p in parts if "functionCall" in p]
            if fc_parts:
                tool_calls = []
                for fc in fc_parts:
                    call_counter += 1
                    cid = str(fc.get("id") or f"call_{call_counter}")
                    name = str(fc.get("name") or "")
                    args = fc.get("args") if isinstance(fc.get("args"), dict) else {}
                    tool_calls.append(
                        {
                            "id": cid,
                            "type": "function",
                            "function": {
                                "name": name,
                                "arguments": json.dumps(args, separators=(",", ":")),
                            },
                        }
                    )
                msg: dict[str, Any] = {
                    "role": "assistant",
                    "content": "\n".join(texts).strip() or None,
                    "tool_calls": tool_calls,
                }
                messages.append(msg)
            elif texts:
                messages.append({"role": "assistant", "content": "\n".join(texts).strip()})
            continue

        # user role: may contain text OR functionResponse parts
        fr_parts = [p["functionResponse"] for p in parts if "functionResponse" in p]
        if fr_parts:
            for fr in fr_parts:
                cid = str(fr.get("id") or "")
                name = str(fr.get("name") or "")
                resp_obj = _strip_none_deep(fr.get("response") or {})
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": cid or f"call_{name}",
                        "name": name,
                        "content": json.dumps(resp_obj, separators=(",", ":")),
                    }
                )
        texts = [str(p["text"]) for p in parts if "text" in p and p["text"] is not None]
        if texts:
            messages.append({"role": "user", "content": "\n".join(texts).strip()})

    return messages


def _strip_ids_for_gemini(contents: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Remove OpenAI-only `id` keys from functionCall/functionResponse before sending to Gemini."""
    cleaned: list[dict[str, Any]] = []
    for turn in contents:
        new_parts = []
        for p in turn.get("parts") or []:
            if "functionCall" in p and isinstance(p["functionCall"], dict):
                fc = {k: v for k, v in p["functionCall"].items() if k != "id"}
                new_parts.append({**p, "functionCall": fc})
            elif "functionResponse" in p and isinstance(p["functionResponse"], dict):
                fr = {k: v for k, v in p["functionResponse"].items() if k != "id"}
                new_parts.append({**p, "functionResponse": fr})
            else:
                new_parts.append(p)
        cleaned.append({"role": turn.get("role", "user"), "parts": new_parts})
    return cleaned


class LLMAdapter:
    """Unified async tool-calling adapter (Groq default, Gemini optional)."""

    def __init__(
        self,
        *,
        provider: str | None = None,
        model: str | None = None,
        api_key: str | None = None,
        timeout: float = 45.0,
        max_retries: int = 3,
    ) -> None:
        settings = get_settings()
        self.provider = (provider or settings.llm_provider or "groq").lower()
        if self.provider == "gemini":
            self.api_key = api_key if api_key is not None else settings.gemini_api_key
            self.model = model or settings.gemini_model
        else:
            self.provider = "groq"
            self.api_key = api_key if api_key is not None else settings.groq_api_key
            self.model = model or settings.groq_model
        self.timeout = timeout
        self.max_retries = max_retries

    async def generate(
        self,
        *,
        system_prompt: str,
        contents: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> LLMResponse:
        if not self.api_key:
            key_name = "GEMINI_API_KEY" if self.provider == "gemini" else "GROQ_API_KEY"
            raise LLMError(
                f"Missing {key_name} in environment/.env.",
                user_message=f"Server AI key ({key_name}) is not configured yet.",
            )
        if self.provider == "gemini":
            return await self._call_gemini(system_prompt=system_prompt, contents=contents, tools=tools)
        return await self._call_groq(system_prompt=system_prompt, contents=contents, tools=tools)

    async def _call_gemini(
        self,
        *,
        system_prompt: str,
        contents: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> LLMResponse:
        declarations = [
            {
                "name": t["name"],
                "description": t.get("description", ""),
                "parameters": sanitize_schema_for_gemini(t.get("inputSchema")),
            }
            for t in tools
        ]
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self.model}:generateContent"
        )
        payload: dict[str, Any] = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": _strip_ids_for_gemini(contents),
            "generationConfig": {"temperature": 0.2},
        }
        if declarations:
            payload["tools"] = [{"functionDeclarations": declarations}]

        async with httpx.AsyncClient(timeout=self.timeout) as client:
            for attempt in range(self.max_retries + 1):
                try:
                    resp = await client.post(url, params={"key": self.api_key}, json=payload)
                except httpx.HTTPError as exc:
                    if attempt < self.max_retries:
                        await asyncio.sleep(2 ** attempt)
                        continue
                    raise LLMError(
                        f"Gemini request failed: {exc}",
                        user_message="Genie could not reach the AI service. Please try again.",
                    ) from exc

                if resp.status_code == 429:
                    if attempt < self.max_retries:
                        await asyncio.sleep(_parse_retry_delay_seconds(resp, attempt))
                        continue
                    raise RateLimitError()
                if resp.status_code in {500, 502, 503, 504} and attempt < self.max_retries:
                    await asyncio.sleep(2.0 * (2 ** attempt))
                    continue
                if resp.status_code >= 400:
                    raise LLMError(
                        f"Gemini HTTP {resp.status_code}",
                        status_code=resp.status_code,
                        user_message="Genie ran into a temporary AI error. Please try again.",
                    )

                data = resp.json()
                candidates = data.get("candidates") or []
                parts = (
                    (candidates[0].get("content") or {}).get("parts") or []
                    if candidates
                    else []
                )
                text_chunks: list[str] = []
                tool_calls: list[ToolCall] = []
                for idx, part in enumerate(parts):
                    if "text" in part and part["text"] is not None:
                        text_chunks.append(str(part["text"]))
                    if "functionCall" in part:
                        fc = part["functionCall"] or {}
                        args = fc.get("args")
                        tool_calls.append(
                            ToolCall(
                                id=f"call_{idx}",
                                name=str(fc.get("name", "")),
                                arguments=dict(args) if isinstance(args, dict) else {},
                                thought_signature=part.get("thoughtSignature"),
                            )
                        )
                usage_meta = data.get("usageMetadata") or {}
                in_tok = int(usage_meta.get("promptTokenCount") or 0)
                out_tok = int(usage_meta.get("candidatesTokenCount") or 0)
                usage = LLMUsage(
                    input_tokens=in_tok,
                    output_tokens=out_tok,
                    cost_usd=estimate_cost_usd(self.model, in_tok, out_tok),
                )
                return LLMResponse(
                    text="".join(text_chunks).strip(),
                    tool_calls=tool_calls,
                    usage=usage,
                    raw_model_parts=list(parts),
                )

        raise RateLimitError()

    async def _call_groq(
        self,
        *,
        system_prompt: str,
        contents: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> LLMResponse:
        messages = _contents_to_openai_messages(system_prompt, contents)
        oa_tools = [
            {
                "type": "function",
                "function": {
                    "name": t["name"],
                    "description": t.get("description", ""),
                    "parameters": _sanitize_schema_for_openai(t.get("inputSchema")),
                },
            }
            for t in tools
        ]
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        body: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": 0.2,
        }
        if oa_tools:
            body["tools"] = oa_tools
            body["tool_choice"] = "auto"

        async with httpx.AsyncClient(timeout=self.timeout) as client:
            for attempt in range(self.max_retries + 1):
                try:
                    resp = await client.post(
                        "https://api.groq.com/openai/v1/chat/completions",
                        headers=headers,
                        json=body,
                    )
                except httpx.HTTPError as exc:
                    if attempt < self.max_retries:
                        await asyncio.sleep(2 ** attempt)
                        continue
                    raise LLMError(
                        f"Groq request failed: {exc}",
                        user_message="Genie could not reach the AI service. Please try again.",
                    ) from exc

                if resp.status_code == 429:
                    if attempt < self.max_retries:
                        await asyncio.sleep(_parse_retry_delay_seconds(resp, attempt))
                        continue
                    raise RateLimitError()
                if resp.status_code in {500, 502, 503, 504} and attempt < self.max_retries:
                    await asyncio.sleep(2.0 * (2 ** attempt))
                    continue
                if resp.status_code >= 400:
                    # Log Groq's reason (never the request headers or API key).
                    logger.warning("Groq HTTP %s: %s", resp.status_code, resp.text[:800])
                    # A badly formed tool call is often fine on a second try.
                    if "tool_use_failed" in resp.text and attempt < self.max_retries:
                        continue
                    raise LLMError(
                        f"Groq HTTP {resp.status_code}",
                        status_code=resp.status_code,
                        user_message="Genie ran into a temporary AI error. Please try again.",
                    )

                data = resp.json()
                msg = data["choices"][0]["message"]
                tool_calls: list[ToolCall] = []
                raw_parts: list[dict[str, Any]] = []
                content_text = (msg.get("content") or "").strip()
                if content_text:
                    raw_parts.append({"text": content_text})

                for idx, tc in enumerate(msg.get("tool_calls") or []):
                    fn = tc.get("function") or {}
                    raw_args = fn.get("arguments") or "{}"
                    try:
                        args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
                    except json.JSONDecodeError:
                        args = {}
                    call_id = str(tc.get("id") or f"call_{idx}")
                    name = str(fn.get("name") or "")
                    tool_calls.append(ToolCall(id=call_id, name=name, arguments=args))
                    raw_parts.append(
                        {"functionCall": {"id": call_id, "name": name, "args": args}}
                    )

                u = data.get("usage") or {}
                in_tok = int(u.get("prompt_tokens") or 0)
                out_tok = int(u.get("completion_tokens") or 0)
                return LLMResponse(
                    text=content_text,
                    tool_calls=tool_calls,
                    usage=LLMUsage(
                        input_tokens=in_tok,
                        output_tokens=out_tok,
                        cost_usd=estimate_cost_usd(self.model, in_tok, out_tok),
                    ),
                    raw_model_parts=raw_parts,
                )

        raise RateLimitError()
