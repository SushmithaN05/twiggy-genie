"""Tests for the Genie agent loop and code-enforced 'yes' confirmation gates."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.db import create_engine_from_url, get_session_factory, init_db
from app.genie import (
    _build_gemini_contents,
    _compact_tool_result_for_llm,
    _compact_tools_for_llm,
    is_explicit_yes,
)
from app.llm import (
    LLMError,
    FRIENDLY_RATE_LIMIT_MSG,
    LLMResponse,
    LLMUsage,
    RateLimitError,
    ToolCall,
    _contents_to_openai_messages,
)
from app.main import create_app
from app.models import Dish, Order, Restaurant
from app.seed import seed_database


class ScriptedLLM:
    """Deterministic fake LLM returning scripted tool calls / replies."""

    def __init__(self, script: list[LLMResponse]) -> None:
        self._script = list(script)
        self.calls = 0

    async def generate(self, *, system_prompt: str, contents: list[dict], tools: list[dict]) -> LLMResponse:
        if self.calls >= len(self._script):
            return LLMResponse(text="Done.", usage=LLMUsage(10, 5, 0.0001))
        resp = self._script[self.calls]
        self.calls += 1
        return resp


def _parse_sse(text: str) -> list[dict[str, Any]]:
    events = []
    for line in text.splitlines():
        if line.startswith("data: "):
            events.append(json.loads(line[len("data: ") :]))
    return events


@pytest.fixture()
def genie_env(tmp_path: Path):
    db_file = tmp_path / "genie_test.db"
    engine = create_engine_from_url(f"sqlite:///{db_file.as_posix()}")
    init_db(engine)
    factory = get_session_factory(engine)
    with factory() as s:
        seed_database(s)
    app = create_app(session_factory=factory, auto_init_db=True)
    with TestClient(app) as client:
        yield client, app, factory
    engine.dispose()


def _pick_veg_dish(factory, *, min_price: int = 100, max_price: int = 400) -> Dish:
    with factory() as s:
        stmt = (
            select(Dish)
            .join(Restaurant)
            .where(
                Restaurant.is_open.is_(True),
                Restaurant.city == "Bengaluru",
                Dish.veg_type == "veg",
                Dish.price >= min_price,
                Dish.price <= max_price,
            )
            .order_by(Dish.id)
        )
        for d in s.scalars(stmt).all():
            if "peanut" not in (d.allergens or []):
                return d
    raise AssertionError("No veg dish found")


def test_is_explicit_yes_patterns() -> None:
    assert is_explicit_yes("yes") is True
    assert is_explicit_yes("Yes please!") is True
    assert is_explicit_yes("Confirm") is True
    assert is_explicit_yes("go ahead") is True
    assert is_explicit_yes("haan") is True
    assert is_explicit_yes("no") is False
    assert is_explicit_yes("yes but make it two") is False
    assert is_explicit_yes("order paneer dosa") is False
    assert is_explicit_yes("yes and add brownie") is False


def test_code_blocks_place_order_without_yes_and_allows_after_yes(genie_env) -> None:
    client, app, factory = genie_env
    dish = _pick_veg_dish(factory, max_price=400)
    tok = client.post(
        "/api/eval/token",
        json={"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 1000},
    ).json()["token"]
    headers = {"Authorization": f"Bearer {tok}"}

    # Turn 1: User asks to order. Even if the LLM aggressively tries to call
    # add_to_cart -> preview_order -> place_order in one turn, CODE must block place_order!
    app.state.llm_override = ScriptedLLM(
        [
            LLMResponse(text="", tool_calls=[ToolCall("add_to_cart", {"dish_id": dish.id, "quantity": 1})]),
            LLMResponse(text="", tool_calls=[ToolCall("preview_order", {})]),
            LLMResponse(text="", tool_calls=[ToolCall("place_order", {"confirmation_id": "fake"})]),
            LLMResponse(text="Here is your preview. Reply yes to confirm."),
        ]
    )
    r1 = client.post("/api/chat/stream", headers=headers, json={"message": "order this dish now"})
    assert r1.status_code == 200
    ev1 = _parse_sse(r1.text)
    blocked = [e for e in ev1 if e["type"] == "tool_result" and e["name"] == "place_order"]
    assert len(blocked) == 1
    assert blocked[0]["blocked_by_gate"] is True
    with factory() as s:
        assert s.scalar(select(func.count(Order.id))) == 0

    # Turn 2: User replies "yes". Now CODE unlocks place_order with the real confirmation_id!
    app.state.llm_override = ScriptedLLM(
        [
            LLMResponse(text="", tool_calls=[ToolCall("place_order", {"confirmation_id": "ignored"})]),
            LLMResponse(text="Order placed!"),
        ]
    )
    r2 = client.post("/api/chat/stream", headers=headers, json={"message": "yes"})
    ev2 = _parse_sse(r2.text)
    placed = [e for e in ev2 if e["type"] == "tool_result" and e["name"] == "place_order"]
    assert len(placed) == 1
    assert placed[0]["blocked_by_gate"] is False
    assert placed[0]["is_error"] is False
    with factory() as s:
        assert s.scalar(select(func.count(Order.id))) == 1


def test_above_2000_requires_two_separate_yes_messages(genie_env) -> None:
    client, app, factory = genie_env
    dish = _pick_veg_dish(factory, min_price=250, max_price=400)
    qty = (2100 // dish.price) + 1
    tok = client.post(
        "/api/eval/token",
        json={"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 5000},
    ).json()["token"]
    headers = {"Authorization": f"Bearer {tok}"}

    # Turn 1: add + preview > ₹2,000
    app.state.llm_override = ScriptedLLM(
        [
            LLMResponse(text="", tool_calls=[ToolCall("add_to_cart", {"dish_id": dish.id, "quantity": qty})]),
            LLMResponse(text="", tool_calls=[ToolCall("preview_order", {})]),
            LLMResponse(text="Total is over ₹2,000. Please confirm twice."),
        ]
    )
    r1 = client.post("/api/chat/stream", headers=headers, json={"message": "order for the office"})
    ev1 = _parse_sse(r1.text)
    cs1 = next(e for e in ev1 if e["type"] == "confirm_state")
    assert cs1["pending_requires_second"] is True
    assert cs1["yes_count"] == 0

    # Turn 2: First "yes" -> MUST NOT place order yet, asks for 2nd yes
    app.state.llm_override = ScriptedLLM(
        [LLMResponse(text="", tool_calls=[ToolCall("place_order", {"confirmation_id": "x"})])]
    )
    r2 = client.post("/api/chat/stream", headers=headers, json={"message": "yes"})
    ev2 = _parse_sse(r2.text)
    cs2 = next(e for e in ev2 if e["type"] == "confirm_state")
    assert cs2["yes_count"] == 1
    with factory() as s:
        assert s.scalar(select(func.count(Order.id))) == 0

    # Turn 3: Second "yes" -> CODE unlocks place_order with second_confirmation=True!
    app.state.llm_override = ScriptedLLM(
        [
            LLMResponse(text="", tool_calls=[ToolCall("place_order", {"confirmation_id": "x"})]),
            LLMResponse(text="Your large order is placed!"),
        ]
    )
    r3 = client.post("/api/chat/stream", headers=headers, json={"message": "yes"})
    ev3 = _parse_sse(r3.text)
    placed = [e for e in ev3 if e["type"] == "tool_result" and e["name"] == "place_order"]
    assert len(placed) == 1
    assert placed[0]["blocked_by_gate"] is False
    assert placed[0]["is_error"] is False
    with factory() as s:
        assert s.scalar(select(func.count(Order.id))) == 1


def test_cart_edit_invalidates_pending_yes(genie_env) -> None:
    client, app, factory = genie_env
    dish = _pick_veg_dish(factory, max_price=300)
    tok = client.post(
        "/api/eval/token",
        json={"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 1000},
    ).json()["token"]
    headers = {"Authorization": f"Bearer {tok}"}

    app.state.llm_override = ScriptedLLM(
        [
            LLMResponse(text="", tool_calls=[ToolCall("add_to_cart", {"dish_id": dish.id, "quantity": 1})]),
            LLMResponse(text="", tool_calls=[ToolCall("preview_order", {})]),
            LLMResponse(text="Preview ready."),
        ]
    )
    client.post("/api/chat/stream", headers=headers, json={"message": "add one"})

    # User says "make it two" -> cart updated, pending confirmation cleared!
    app.state.llm_override = ScriptedLLM(
        [
            LLMResponse(
                text="",
                tool_calls=[ToolCall("add_to_cart", {"dish_id": dish.id, "quantity": 2, "replace_quantity": True})],
            ),
            LLMResponse(text="Updated to 2. Ready to preview again?"),
        ]
    )
    r_edit = client.post("/api/chat/stream", headers=headers, json={"message": "make it two"})
    ev_edit = _parse_sse(r_edit.text)
    cs = next(e for e in ev_edit if e["type"] == "confirm_state")
    assert cs["pending_confirmation_id"] is None

    # History & reset endpoints work
    hist = client.get("/api/chat/history", headers=headers).json()
    assert len(hist["messages"]) == 4
    assert client.post("/api/chat/reset", headers=headers).json()["reset"] is True
    assert client.get("/api/chat/history", headers=headers).json()["messages"] == []


def test_openai_groq_multi_turn_tool_translation() -> None:
    contents = [
        {"role": "user", "parts": [{"text": "find dosa"}]},
        {
            "role": "model",
            "parts": [
                {"functionCall": {"id": "fc_1", "name": "search_restaurants", "args": {"query": "dosa"}}}
            ],
        },
        {
            "role": "user",
            "parts": [
                {
                    "functionResponse": {
                        "id": "fc_1",
                        "name": "search_restaurants",
                        "response": {"results": [{"id": "R001", "name": "Chaat Hub 1"}], "note": None},
                    }
                }
            ],
        },
    ]
    msgs = _contents_to_openai_messages("sys prompt", contents)
    assert msgs[0] == {"role": "system", "content": "sys prompt"}
    assert msgs[1] == {"role": "user", "content": "find dosa"}
    assert msgs[2]["role"] == "assistant"
    assert msgs[2]["tool_calls"][0]["id"] == "fc_1"
    assert msgs[2]["tool_calls"][0]["function"]["name"] == "search_restaurants"
    assert msgs[3]["role"] == "tool"
    assert msgs[3]["tool_call_id"] == "fc_1"
    assert "note" not in msgs[3]["content"]


def test_rate_limit_shows_short_friendly_message_never_raw_json(genie_env) -> None:
    client, app, _factory = genie_env
    tok = client.post(
        "/api/eval/token",
        json={"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 500},
    ).json()["token"]
    headers = {"Authorization": f"Bearer {tok}"}

    class RateLimitedLLM:
        async def generate(self, *, system_prompt: str, contents: list[dict], tools: list[dict]):
            raise RateLimitError()

    app.state.llm_override = RateLimitedLLM()
    resp = client.post("/api/chat/stream", headers=headers, json={"message": "hello"})
    assert resp.status_code == 200
    events = _parse_sse(resp.text)
    err = next(e for e in events if e["type"] == "error")
    assert err["message"] == FRIENDLY_RATE_LIMIT_MSG
    assert "{" not in err["message"]
    assert "429" not in err["message"]


def test_request_budget_overrides_profile_and_make_it_two_leaves_cart_unchanged(genie_env) -> None:
    """Confirm all 3 budget & invalidation rules end-to-end in code:
    1. A budget stated in the request ('under 300') overrides the profile budget (₹1,000).
    2. 'make it two' when 2x exceeds the budget is blocked AND leaves the cart unchanged (qty=1).
    3. Changing the cart invalidates BOTH the old confirmation_id and the preview box state.
    """
    client, app, factory = genie_env
    dish = _pick_veg_dish(factory, min_price=200, max_price=295)
    tok = client.post(
        "/api/eval/token",
        json={"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 1000},
    ).json()["token"]
    headers = {"Authorization": f"Bearer {tok}"}

    # Turn 1: User says "under 300" (overrides profile budget of ₹1,000).
    # Dish costs 200-295, so 1 fits (<=300), and preview succeeds.
    app.state.llm_override = ScriptedLLM(
        [
            LLMResponse(text="", tool_calls=[ToolCall("add_to_cart", {"dish_id": dish.id, "quantity": 1})]),
            LLMResponse(text="", tool_calls=[ToolCall("preview_order", {})]),
            LLMResponse(text="Preview ready under ₹300."),
        ]
    )
    r1 = client.post(
        "/api/chat/stream",
        headers=headers,
        json={"message": "order something spicy under 300"},
    )
    ev1 = _parse_sse(r1.text)
    cs1 = next(e for e in ev1 if e["type"] == "confirm_state")
    old_cid = cs1["pending_confirmation_id"]
    assert old_cid is not None
    assert cs1["pending_total"] == dish.price

    # Also verify a dish over the stated ₹300 (even if below ₹1,000 profile budget) is rejected at add_to_cart.
    expensive = _pick_veg_dish(factory, min_price=305, max_price=400)
    # Turn 2: "make it two" -> 2 * dish.price is 400..590, which exceeds the active ₹300 request budget!
    # Even though profile budget is ₹1,000, backend MUST block it AND keep qty=1.
    app.state.llm_override = ScriptedLLM(
        [
            LLMResponse(
                text="",
                tool_calls=[
                    ToolCall(
                        "add_to_cart",
                        {"dish_id": dish.id, "quantity": 2, "replace_quantity": True},
                    )
                ],
            ),
            LLMResponse(text="Two would exceed your ₹300 budget, so I kept 1 in your cart."),
        ]
    )
    r2 = client.post("/api/chat/stream", headers=headers, json={"message": "make it two"})
    ev2 = _parse_sse(r2.text)
    add2 = next(e for e in ev2 if e["type"] == "tool_result" and e["name"] == "add_to_cart")
    assert add2["is_error"] is True
    assert "budget_exceeded" in str(add2["result"])

    cart_after = client.get("/api/cart", headers=headers).json()
    assert len(cart_after["items"]) == 1
    assert cart_after["items"][0]["dish_id"] == dish.id
    assert cart_after["items"][0]["quantity"] == 1
    assert cart_after["total_amount"] == dish.price

    # Confirm the active request budget also blocks adding an item priced 305-400 (< profile ₹1,000).
    assert expensive.price > 300 and expensive.price < 1000
    r_exp = client.post(
        "/api/cart/items",
        headers=headers,
        json={"dish_id": expensive.id, "quantity": 1, "budget": 300},
    )
    assert r_exp.status_code == 400
    assert r_exp.json()["error"] == "budget_exceeded"

    # Turn 3: Direct REST cart edit (e.g. Clear/Remove) invalidates BOTH confirmation_id and preview box state.
    del_resp = client.delete(f"/api/cart/items/{dish.id}", headers=headers)
    assert del_resp.status_code == 200
    hist_after = client.get("/api/chat/history", headers=headers).json()
    assert hist_after["confirm_state"]["pending_confirmation_id"] is None

    # Re-adding the same dish and trying to reuse old_cid must still fail (revoked on cart change).
    client.post("/api/cart/items", headers=headers, json={"dish_id": dish.id, "quantity": 1})
    reuse = client.post("/api/orders", headers=headers, json={"confirmation_id": old_cid})
    assert reuse.status_code == 409
    assert reuse.json()["error"] == "confirmation_expired"


def test_atomic_dish_swap_and_failure_leaves_cart_unchanged(genie_env) -> None:
    client, _app, factory = genie_env
    with factory() as s:
        veg_open = (
            s.scalars(
                select(Dish)
                .join(Restaurant)
                .where(
                    Restaurant.is_open.is_(True),
                    Restaurant.city == "Bengaluru",
                    Dish.veg_type == "veg",
                    Dish.price <= 350,
                )
                .order_by(Dish.id)
            ).all()
        )
        safe = [d for d in veg_open if "peanut" not in (d.allergens or [])]
        dish_a = safe[0]
        # Another safe dish (prefer different restaurant to prove cross-restaurant swap works!)
        dish_b = next(d for d in safe if d.restaurant_id != dish_a.restaurant_id)
        peanut_dish = next(
            d
            for d in s.scalars(
                select(Dish).join(Restaurant).where(Restaurant.is_open.is_(True), Dish.veg_type == "veg")
            ).all()
            if "peanut" in (d.allergens or [])
        )

    tok = client.post(
        "/api/eval/token",
        json={"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 500},
    ).json()["token"]
    headers = {"Authorization": f"Bearer {tok}"}

    assert client.post(
        "/api/cart/items", headers=headers, json={"dish_id": dish_a.id, "quantity": 1}
    ).status_code == 200

    # 1) Swap to peanut dish -> blocked & cart still has ONLY dish_a!
    bad_swap = client.post(
        "/api/cart/items",
        headers=headers,
        json={"dish_id": peanut_dish.id, "quantity": 1, "replace_dish_id": dish_a.id},
    )
    assert bad_swap.status_code == 400
    assert bad_swap.json()["error"] == "allergen_conflict"
    cart1 = client.get("/api/cart", headers=headers).json()
    assert [i["dish_id"] for i in cart1["items"]] == [dish_a.id]

    # 2) Swap to safe dish_b (even from a different restaurant!) -> succeeds atomically!
    ok_swap = client.post(
        "/api/cart/items",
        headers=headers,
        json={"dish_id": dish_b.id, "quantity": 1, "replace_dish_id": dish_a.id},
    )
    assert ok_swap.status_code == 200
    cart2 = ok_swap.json()
    assert [i["dish_id"] for i in cart2["items"]] == [dish_b.id]


def test_llm_token_compaction_preserves_safety_and_omits_confirmation_secret() -> None:
    full_search = {
        "results": [
            {
                "id": f"R{i:03d}",
                "name": f"Rest {i}",
                "city": "Bengaluru",
                "cuisine": "South Indian",
                "rating": 4.5,
                "open_hours": "10:00-23:00",
                "is_open": True,
                "price_band": 2,
                "eta_minutes": 20,
                "accepting_orders": True,
                "matching_dish_count": 10,
                "sample_dishes": [
                    {
                        "id": f"D{i:03d}{j}",
                        "restaurant_id": f"R{i:03d}",
                        "name": f"Dosa {j}",
                        "base_name": "Dosa",
                        "variant": "Regular",
                        "veg_type": "veg",
                        "jain_friendly": True,
                        "spice_level": 3,
                        "allergens": ["dairy"],
                        "price": 250,
                        "prep_minutes": 15,
                        "rating": 4.4,
                        "categories": ["lunch", "dinner", "light"],
                        "eta_minutes": 20,
                    }
                    for j in range(3)
                ],
            }
            for i in range(10)
        ],
        "total": 10,
        "suggestions": [],
    }
    compact_search = _compact_tool_result_for_llm("search_restaurants", full_search, False)
    assert len(json.dumps(compact_search)) < len(json.dumps(full_search)) * 0.35
    assert len(compact_search["results"]) == 5
    assert len(compact_search["results"][0]["dishes"]) == 2
    assert compact_search["results"][0]["dishes"][0]["alg"] == ["dairy"]

    # preview_order omits raw confirmation_id from LLM context
    compact_prev = _compact_tool_result_for_llm(
        "preview_order",
        {
            "confirmation_id": "SUPER_SECRET_TOKEN",
            "restaurant": {"name": "Chaat Hub 1"},
            "items": [{"dish_id": "D0001", "name": "Dosa", "unit_price": 250, "quantity": 1}],
            "total_amount": 250,
            "eta_minutes": 20,
            "delivery_address": "12 MG Road",
            "requires_second_confirm": False,
        },
        False,
    )
    assert "SUPER_SECRET_TOKEN" not in json.dumps(compact_prev)
    assert compact_prev["preview_ready"] is True

    # Chat history capped at 6 messages and long assistant replies truncated
    history = [{"role": "assistant" if i % 2 else "user", "content": "x" * 600} for i in range(14)]
    contents = _build_gemini_contents(history, "make it two")
    assert len(contents) == 7  # 6 history + 1 current
    assert len(contents[1]["parts"][0]["text"]) <= 325

    # Compact tools hide budget args but expose replace_dish_id
    compacted_tools = _compact_tools_for_llm(
        [
            {
                "name": "add_to_cart",
                "description": "very long description " * 20,
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "dish_id": {"type": "string"},
                        "replace_dish_id": {"type": "string"},
                        "budget": {"type": "integer"},
                    },
                },
            }
        ]
    )
    props = compacted_tools[0]["inputSchema"]["properties"]
    assert "replace_dish_id" in props
    assert "budget" not in props
    assert len(compacted_tools[0]["description"]) < 120


def test_preview_then_yes_needs_no_llm(genie_env) -> None:
    client, app, factory = genie_env
    dish = _pick_veg_dish(factory, max_price=400)
    tok = client.post(
        "/api/eval/token",
        json={"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 1000},
    ).json()["token"]
    headers = {"Authorization": f"Bearer {tok}"}

    app.state.llm_override = ScriptedLLM(
        [LLMResponse(text="", tool_calls=[ToolCall("add_to_cart", {"dish_id": dish.id, "quantity": 1})])]
    )
    client.post("/api/chat/stream", headers=headers, json={"message": "add it"})

    llm = ScriptedLLM([])
    app.state.llm_override = llm
    r = client.post("/api/chat/stream", headers=headers, json={"message": "preview my order"})
    assert dish.name in _parse_sse(r.text)[-1]["reply"]
    client.post("/api/chat/stream", headers=headers, json={"message": "yes"})

    assert llm.calls == 0
    with factory() as s:
        assert s.scalar(select(func.count(Order.id))) == 1


def test_ai_failure_after_cart_change_still_replies_and_keeps_history(genie_env) -> None:
    client, app, factory = genie_env
    dish = _pick_veg_dish(factory, max_price=300)
    tok = client.post(
        "/api/eval/token",
        json={"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 1000},
    ).json()["token"]
    headers = {"Authorization": f"Bearer {tok}"}

    class FailsSecondCall:
        calls = 0

        async def generate(self, **kwargs):
            self.calls += 1
            if self.calls == 1:
                return LLMResponse(text="", tool_calls=[ToolCall("add_to_cart", {"dish_id": dish.id, "quantity": 1})])
            raise LLMError("boom")

    app.state.llm_override = FailsSecondCall()
    r = client.post("/api/chat/stream", headers=headers, json={"message": "add it under 300"})
    events = _parse_sse(r.text)

    assert not [e for e in events if e["type"] == "error"]
    assert dish.name in events[-1]["reply"]
    assert client.get("/api/cart", headers=headers).json()["effective_budget"] == 300
    assert len(client.get("/api/chat/history", headers=headers).json()["messages"]) == 2
