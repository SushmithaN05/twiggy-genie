import asyncio

import httpx

from app import llm


def test_groq_retries_malformed_tool_call(monkeypatch):
    calls = []

    async def fake_post(self, url, **kwargs):
        calls.append(url)
        if len(calls) == 1:
            return httpx.Response(400, json={"error": {"code": "tool_use_failed"}})
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    adapter = llm.LLMAdapter.__new__(llm.LLMAdapter)
    adapter.api_key, adapter.model = "test", "openai/gpt-oss-20b"
    adapter.timeout, adapter.max_retries = 5, 2

    result = asyncio.run(adapter._call_groq(system_prompt="s", contents=[], tools=[]))

    assert result.text == "ok"
    assert len(calls) == 2
