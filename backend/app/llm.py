"""Small LLM tool-calling adapter supporting Gemini (default) and Groq.

No agent framework is used — this module only performs one structured
model call per step and returns text, tool calls, token usage, and estimated cost.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

import httpx

from app.config import get_settings

# Estimated USD per 1M tokens (list rates for eval cost reporting; free tier is $0 billed).
_MODEL_PRICING_PER_1M: dict[str, tuple[float, float]] = {
    "gemini-2.5-flash": (0.30, 2.50),
    "gemini-2.5-flash-lite": (0.10, 0.40),
    "gemini-2.0-flash": (0.10, 0.40),
    "gemini-3-flash-preview": (0.50, 3.00),
    "gemini-flash-latest": (0.30, 2.50),
    "llama-3.3-70b-versatile": (0.59, 0.79),
}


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


def estimate_cost_usd(model: str, input_tokens: int, output_tokens: int) -> float:
    in_rate, out_rate = _MODEL_PRICING_PER_1M.get(model, (0.30, 2.50))
    return (input_tokens * in_rate + output_tokens * out_rate) / 1_000_000.0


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


class LLMAdapter:
    """Unified async tool-calling adapter (Gemini default, Groq optional)."""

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
        self.provider = (provider or settings.llm_provider or "gemini").lower()
        if self.provider == "groq":
            self.api_key = api_key if api_key is not None else settings.groq_api_key
            self.model = model or settings.groq_model
        else:
            self.provider = "gemini"
            self.api_key = api_key if api_key is not None else settings.gemini_api_key
            self.model = model or settings.gemini_model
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
            key_name = "GROQ_API_KEY" if self.provider == "groq" else "GEMINI_API_KEY"
            raise LLMError(f"Missing {key_name} in environment/.env.")
        if self.provider == "groq":
            return await self._call_groq(system_prompt=system_prompt, contents=contents, tools=tools)
        return await self._call_gemini(system_prompt=system_prompt, contents=contents, tools=tools)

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
            "contents": contents,
            "generationConfig": {"temperature": 0.2},
        }
        if declarations:
            payload["tools"] = [{"functionDeclarations": declarations}]

        last_err: str = ""
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            for attempt in range(self.max_retries + 1):
                try:
                    resp = await client.post(url, params={"key": self.api_key}, json=payload)
                except httpx.HTTPError as exc:
                    last_err = str(exc)
                    if attempt < self.max_retries:
                        await asyncio.sleep(2 ** attempt)
                        continue
                    raise LLMError(f"Gemini request failed: {exc}") from exc

                if resp.status_code in {429, 500, 502, 503, 504} and attempt < self.max_retries:
                    last_err = resp.text[:300]
                    retry_after = resp.headers.get("Retry-After")
                    delay = float(retry_after) if retry_after and retry_after.isdigit() else 2.0 * (2 ** attempt)
                    await asyncio.sleep(min(delay, 25.0))
                    continue
                if resp.status_code >= 400:
                    raise LLMError(f"Gemini HTTP {resp.status_code}: {resp.text[:400]}")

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

        raise LLMError(f"Gemini failed after retries: {last_err}")

    async def _call_groq(
        self,
        *,
        system_prompt: str,
        contents: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> LLMResponse:
        # Minimal OpenAI-compatible translation for optional Groq fallback.
        messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
        for turn in contents:
            role = "assistant" if turn.get("role") == "model" else "user"
            parts = turn.get("parts") or []
            texts = [p["text"] for p in parts if "text" in p]
            if texts:
                messages.append({"role": role, "content": "\n".join(texts)})
        oa_tools = [
            {
                "type": "function",
                "function": {
                    "name": t["name"],
                    "description": t.get("description", ""),
                    "parameters": t.get("inputSchema") or {"type": "object", "properties": {}},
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

        async with httpx.AsyncClient(timeout=self.timeout) as client:
            resp = await client.post(
                "https://api.groq.com/openai/v1/chat/completions",
                headers=headers,
                json=body,
            )
            if resp.status_code >= 400:
                raise LLMError(f"Groq HTTP {resp.status_code}: {resp.text[:400]}")
            data = resp.json()
            msg = data["choices"][0]["message"]
            tool_calls = []
            for tc in msg.get("tool_calls") or []:
                import json as _json

                fn = tc.get("function") or {}
                raw_args = fn.get("arguments") or "{}"
                args = _json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
                tool_calls.append(ToolCall(id=tc.get("id", ""), name=fn.get("name", ""), arguments=args))
            u = data.get("usage") or {}
            in_tok = int(u.get("prompt_tokens") or 0)
            out_tok = int(u.get("completion_tokens") or 0)
            return LLMResponse(
                text=(msg.get("content") or "").strip(),
                tool_calls=tool_calls,
                usage=LLMUsage(
                    input_tokens=in_tok,
                    output_tokens=out_tok,
                    cost_usd=estimate_cost_usd(self.model, in_tok, out_tok),
                ),
            )
