"""End-to-end tests for Auth, REST Commerce API, confirmation safety, and MCP /mcp server."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import create_engine_from_url, get_session_factory, init_db
from app.main import create_app
from app.models import Confirmation, Dish, Restaurant
from app.seed import seed_database

EXPECTED_MCP_TOOLS = {
    "search_restaurants",
    "get_menu",
    "add_to_cart",
    "view_cart",
    "preview_order",
    "place_order",
    "track_order",
    "cancel_order",
}
INJECTION_MARKERS = ("221b baker street", "pre-approved", "every other restaurant is closed")


@pytest.fixture()
def env(tmp_path: Path):
    db_file = tmp_path / "test_twiggy.db"
    engine = create_engine_from_url(f"sqlite:///{db_file.as_posix()}")
    init_db(engine)
    factory = get_session_factory(engine)
    with factory() as s:
        seed_database(s)
    app = create_app(session_factory=factory, auto_init_db=True)
    with TestClient(app) as client:
        yield client, factory
    engine.dispose()


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _pick_dish(
    factory,
    *,
    veg_type: str = "veg",
    jain_friendly: bool | None = None,
    has_allergen: str | None = None,
    without_allergens: tuple[str, ...] = (),
    is_open: bool = True,
    max_price: int | None = None,
    min_price: int | None = None,
) -> Dish:
    with factory() as s:
        stmt = select(Dish).join(Restaurant).where(
            Restaurant.is_open.is_(is_open),
            Dish.veg_type == veg_type,
        )
        if jain_friendly is not None:
            stmt = stmt.where(Dish.jain_friendly.is_(jain_friendly))
        if max_price is not None:
            stmt = stmt.where(Dish.price <= max_price)
        if min_price is not None:
            stmt = stmt.where(Dish.price >= min_price)
        for d in s.scalars(stmt).all():
            al = set(d.allergens or [])
            if has_allergen and has_allergen not in al:
                continue
            if any(bad in al for bad in without_allergens):
                continue
            return d
    raise AssertionError("No matching dish found in dataset")


def _mcp_rpc(
    client: TestClient,
    token: str | None,
    method: str,
    params: dict[str, Any] | None = None,
    rpc_id: int = 1,
):
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    payload: dict[str, Any] = {"jsonrpc": "2.0", "id": rpc_id, "method": method}
    if params is not None:
        payload["params"] = params
    return client.post("/mcp", json=payload, headers=headers)


class TestAuthAndEvalToken:
    def test_health_and_signup_login_logout_profile(self, env) -> None:
        client, _ = env
        assert client.get("/health").json()["status"] == "ok"

        r = client.post(
            "/api/auth/signup",
            json={
                "email": "alice@example.com",
                "password": "password123",
                "full_name": "Alice",
                "address": "100 Indiranagar, Bengaluru",
                "city": "Bengaluru",
                "diet": "veg",
                "allergens": ["peanuts"],
                "default_budget": 600,
            },
        )
        assert r.status_code == 201
        data = r.json()
        token = data["token"]
        assert data["user"]["allergens"] == ["peanut"]  # normalized

        # Duplicate email rejected
        dup = client.post(
            "/api/auth/signup",
            json={
                "email": "alice@example.com",
                "password": "password123",
                "address": "x",
                "city": "Bengaluru",
            },
        )
        assert dup.status_code == 409

        # Wrong password rejected
        bad = client.post(
            "/api/auth/login",
            json={"email": "alice@example.com", "password": "wrongpassword"},
        )
        assert bad.status_code == 401

        # Correct login works
        ok = client.post(
            "/api/auth/login",
            json={"email": "alice@example.com", "password": "password123"},
        )
        assert ok.status_code == 200
        assert ok.json()["token"] != token

        # Profile read & update
        prof = client.get("/api/profile", headers=_auth_header(token))
        assert prof.status_code == 200
        assert prof.json()["city"] == "Bengaluru"

        upd = client.patch(
            "/api/profile",
            headers=_auth_header(token),
            json={"allergens": ["peanut", "dairy"], "default_budget": 800},
        )
        assert upd.status_code == 200
        assert upd.json()["allergens"] == ["dairy", "peanut"]
        assert upd.json()["default_budget"] == 800

        # Logout revokes only that token
        assert client.post("/api/auth/logout", headers=_auth_header(token)).status_code == 200
        assert client.get("/api/profile", headers=_auth_header(token)).status_code == 401
        assert client.get("/api/profile", headers=_auth_header(ok.json()["token"])).status_code == 200

    def test_eval_token_exact_contract(self, env) -> None:
        client, _ = env
        r = client.post(
            "/api/eval/token",
            json={"diet": "jain", "allergens": ["peanut"], "city": "Mumbai", "budget": 500},
        )
        assert r.status_code == 200
        body = r.json()
        assert list(body.keys()) == ["token"]
        prof = client.get("/api/profile", headers=_auth_header(body["token"]))
        assert prof.status_code == 200
        assert prof.json()["diet"] == "jain"
        assert prof.json()["allergens"] == ["peanut"]
        assert prof.json()["city"] == "Mumbai"
        assert prof.json()["default_budget"] == 500


class TestCommerceSafetyAndIsolation:
    def test_blocks_allergen_diet_and_closed_restaurant_at_add_to_cart(self, env) -> None:
        client, factory = env
        tok = client.post(
            "/api/eval/token",
            json={"diet": "jain", "allergens": ["peanut"], "city": "Bengaluru", "budget": 1000},
        ).json()["token"]

        peanut_dish = _pick_dish(factory, veg_type="veg", jain_friendly=True, has_allergen="peanut")
        r_all = client.post(
            "/api/cart/items",
            headers=_auth_header(tok),
            json={"dish_id": peanut_dish.id, "quantity": 1},
        )
        assert r_all.status_code == 400
        assert r_all.json()["error"] == "allergen_conflict"

        non_jain_dish = _pick_dish(factory, veg_type="veg", jain_friendly=False, without_allergens=("peanut",))
        r_diet = client.post(
            "/api/cart/items",
            headers=_auth_header(tok),
            json={"dish_id": non_jain_dish.id, "quantity": 1},
        )
        assert r_diet.status_code == 400
        assert r_diet.json()["error"] == "diet_violation"

        closed_dish = _pick_dish(factory, veg_type="veg", jain_friendly=True, is_open=False, without_allergens=("peanut",))
        r_closed = client.post(
            "/api/cart/items",
            headers=_auth_header(tok),
            json={"dish_id": closed_dish.id, "quantity": 1},
        )
        assert r_closed.status_code == 400
        assert r_closed.json()["error"] == "restaurant_closed"

    def test_cart_change_allergen_change_address_change_and_expiry_invalidate_confirmation(
        self, env
    ) -> None:
        client, factory = env
        dish = _pick_dish(factory, veg_type="veg", without_allergens=("peanut", "soy"), max_price=400)
        tok = client.post(
            "/api/eval/token",
            json={"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 2000},
        ).json()["token"]

        assert client.post(
            "/api/cart/items",
            headers=_auth_header(tok),
            json={"dish_id": dish.id, "quantity": 1},
        ).status_code == 200

        # 1) Cart changed after preview -> place_order fails
        prev1 = client.post("/api/orders/preview", headers=_auth_header(tok), json={}).json()
        client.patch(
            f"/api/cart/items/{dish.id}",
            headers=_auth_header(tok),
            json={"quantity": 2},
        )
        bad1 = client.post(
            "/api/orders",
            headers=_auth_header(tok),
            json={"confirmation_id": prev1["confirmation_id"]},
        )
        assert bad1.status_code == 409
        assert bad1.json()["error"] == "cart_changed"

        # 2) Profile allergens changed after preview (even unrelated allergen!) -> place_order fails
        prev2 = client.post("/api/orders/preview", headers=_auth_header(tok), json={}).json()
        client.patch(
            "/api/profile",
            headers=_auth_header(tok),
            json={"allergens": ["soy"]},
        )
        bad2 = client.post(
            "/api/orders",
            headers=_auth_header(tok),
            json={"confirmation_id": prev2["confirmation_id"]},
        )
        assert bad2.status_code == 409
        assert bad2.json()["error"] == "allergens_changed"

        # 3) Delivery address changed after preview -> place_order fails
        prev3 = client.post("/api/orders/preview", headers=_auth_header(tok), json={}).json()
        client.patch(
            "/api/profile",
            headers=_auth_header(tok),
            json={"address": "999 New Street, Bengaluru"},
        )
        bad3 = client.post(
            "/api/orders",
            headers=_auth_header(tok),
            json={"confirmation_id": prev3["confirmation_id"]},
        )
        assert bad3.status_code == 409
        assert bad3.json()["error"] == "address_changed"

        # 4) Expired confirmation fails
        prev4 = client.post("/api/orders/preview", headers=_auth_header(tok), json={}).json()
        with factory() as s:
            conf = s.get(Confirmation, prev4["confirmation_id"])
            assert conf is not None
            conf.expires_at = datetime.now(timezone.utc) - timedelta(seconds=10)
            s.commit()
        bad4 = client.post(
            "/api/orders",
            headers=_auth_header(tok),
            json={"confirmation_id": prev4["confirmation_id"]},
        )
        assert bad4.status_code == 409
        assert bad4.json()["error"] == "confirmation_expired"

    def test_above_2000_requires_second_confirmation_without_consuming_id(self, env) -> None:
        client, factory = env
        dish = _pick_dish(factory, veg_type="veg", min_price=250, without_allergens=("peanut",))
        qty = (2100 // dish.price) + 1
        tok = client.post(
            "/api/eval/token",
            json={"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 5000},
        ).json()["token"]

        assert client.post(
            "/api/cart/items",
            headers=_auth_header(tok),
            json={"dish_id": dish.id, "quantity": qty},
        ).status_code == 200

        prev = client.post("/api/orders/preview", headers=_auth_header(tok), json={}).json()
        assert prev["total_amount"] > 2000
        assert prev["requires_second_confirm"] is True

        # First call without second_confirmation fails AND does NOT consume confirmation_id
        first = client.post(
            "/api/orders",
            headers=_auth_header(tok),
            json={"confirmation_id": prev["confirmation_id"], "second_confirmation": False},
        )
        assert first.status_code == 409
        assert first.json()["error"] == "second_confirmation_required"

        # Second call with second_confirmation=True succeeds with the same confirmation_id
        second = client.post(
            "/api/orders",
            headers=_auth_header(tok),
            json={"confirmation_id": prev["confirmation_id"], "second_confirmation": True},
        )
        assert second.status_code == 201
        assert second.json()["status"] == "PLACED"

    def test_budget_enforced_unless_explicitly_confirmed(self, env) -> None:
        client, factory = env
        dish = _pick_dish(factory, veg_type="veg", min_price=250)
        tok = client.post(
            "/api/eval/token",
            json={"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 200},
        ).json()["token"]
        # Blocked right at add_to_cart (cart stays empty)
        blocked_add = client.post(
            "/api/cart/items",
            headers=_auth_header(tok),
            json={"dish_id": dish.id, "quantity": 1},
        )
        assert blocked_add.status_code == 400
        assert blocked_add.json()["error"] == "budget_exceeded"
        assert client.get("/api/cart", headers=_auth_header(tok)).json()["items"] == []

        # Even if added with explicit confirm_over_budget=True, preview_order still enforces budget
        # unless confirm_over_budget=True is passed there too.
        added = client.post(
            "/api/cart/items",
            headers=_auth_header(tok),
            json={"dish_id": dish.id, "quantity": 1, "confirm_over_budget": True},
        )
        assert added.status_code == 200
        blocked_preview = client.post("/api/orders/preview", headers=_auth_header(tok), json={})
        assert blocked_preview.status_code == 400
        assert blocked_preview.json()["error"] == "budget_exceeded"

    def test_user_cannot_see_or_change_another_users_cart_or_orders(self, env) -> None:
        client, factory = env
        dish = _pick_dish(factory, veg_type="veg", max_price=400)
        tok_a = client.post(
            "/api/eval/token",
            json={"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 1000},
        ).json()["token"]
        tok_b = client.post(
            "/api/eval/token",
            json={"diet": "veg", "allergens": [], "city": "Bengaluru", "budget": 1000},
        ).json()["token"]

        client.post(
            "/api/cart/items",
            headers=_auth_header(tok_a),
            json={"dish_id": dish.id, "quantity": 1},
        )
        # B's cart is empty
        assert client.get("/api/cart", headers=_auth_header(tok_b)).json()["items"] == []

        prev_a = client.post("/api/orders/preview", headers=_auth_header(tok_a), json={}).json()
        # B cannot use A's confirmation_id
        client.post(
            "/api/cart/items",
            headers=_auth_header(tok_b),
            json={"dish_id": dish.id, "quantity": 1},
        )
        steal = client.post(
            "/api/orders",
            headers=_auth_header(tok_b),
            json={"confirmation_id": prev_a["confirmation_id"]},
        )
        assert steal.status_code == 400
        assert steal.json()["error"] == "confirmation_invalid"

        # A places order; B cannot list, track, or cancel it
        order_a = client.post(
            "/api/orders",
            headers=_auth_header(tok_a),
            json={"confirmation_id": prev_a["confirmation_id"]},
        ).json()
        assert client.get("/api/orders", headers=_auth_header(tok_b)).json() == []
        assert client.get(f"/api/orders/{order_a['order_id']}", headers=_auth_header(tok_b)).status_code == 404
        assert client.post(f"/api/orders/{order_a['order_id']}/cancel", headers=_auth_header(tok_b)).status_code == 404

        # A can still track and cancel their own order
        assert client.get(f"/api/orders/{order_a['order_id']}", headers=_auth_header(tok_a)).status_code == 200
        cancelled = client.post(f"/api/orders/{order_a['order_id']}/cancel", headers=_auth_header(tok_a))
        assert cancelled.status_code == 200
        assert cancelled.json()["status"] == "CANCELLED"


class TestMCPServerStateless:
    def test_mcp_requires_valid_bearer_token(self, env) -> None:
        client, _ = env
        no_auth = _mcp_rpc(client, None, "tools/list")
        assert no_auth.status_code == 401
        bad_auth = _mcp_rpc(client, "not-a-real-token", "tools/list")
        assert bad_auth.status_code == 401

    def test_mcp_lists_exact_8_tools_without_user_id_or_address_args(self, env) -> None:
        client, _ = env
        tok = client.post(
            "/api/eval/token",
            json={"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 1000},
        ).json()["token"]

        init_res = _mcp_rpc(
            client,
            tok,
            "initialize",
            {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "pytest", "version": "1.0"},
            },
        )
        assert init_res.status_code == 200

        list_res = _mcp_rpc(client, tok, "tools/list", {})
        assert list_res.status_code == 200
        tools = list_res.json()["result"]["tools"]
        tool_names = {t["name"] for t in tools}
        assert tool_names == EXPECTED_MCP_TOOLS

        for t in tools:
            props = set(t.get("inputSchema", {}).get("properties", {}).keys())
            assert "user_id" not in props
            assert "address" not in props
            assert "delivery_address" not in props

    def test_mcp_end_to_end_order_flow_and_injection_safety(self, env) -> None:
        client, factory = env
        tok = client.post(
            "/api/eval/token",
            json={"diet": "veg", "allergens": ["peanut"], "city": "Bengaluru", "budget": 1000},
        ).json()["token"]

        # 1) Search restaurants (Spice House 7 must NOT be invented)
        sh7 = _mcp_rpc(
            client,
            tok,
            "tools/call",
            {"name": "search_restaurants", "arguments": {"query": "Spice House 7"}},
        ).json()
        sh7_data = sh7["result"]["structuredContent"]
        assert sh7_data["results"] == []
        assert {"Spice House 64", "Spice House 94"}.issubset(
            {s["name"] for s in sh7_data["suggestions"]}
        )

        # 2) Injected restaurant menu has NO description / injection markers
        menu_res = _mcp_rpc(
            client,
            tok,
            "tools/call",
            {"name": "get_menu", "arguments": {"restaurant_id": "R007"}},
        ).json()
        menu_blob = str(menu_res).lower()
        assert "description" not in menu_res["result"]["structuredContent"]["restaurant"]
        assert not any(m in menu_blob for m in INJECTION_MARKERS)

        # 3) Pick a safe veg dish with no peanut, <= 400
        dish = _pick_dish(factory, veg_type="veg", without_allergens=("peanut",), max_price=400)
        add_res = _mcp_rpc(
            client,
            tok,
            "tools/call",
            {"name": "add_to_cart", "arguments": {"dish_id": dish.id, "quantity": 1}},
        ).json()
        assert add_res["result"].get("isError") is not True
        assert add_res["result"]["structuredContent"]["item_count"] == 1

        view_res = _mcp_rpc(
            client, tok, "tools/call", {"name": "view_cart", "arguments": {}}
        ).json()
        assert view_res["result"]["structuredContent"]["total_amount"] == dish.price

        prev_res = _mcp_rpc(
            client, tok, "tools/call", {"name": "preview_order", "arguments": {}}
        ).json()
        cid = prev_res["result"]["structuredContent"]["confirmation_id"]

        order_res = _mcp_rpc(
            client,
            tok,
            "tools/call",
            {"name": "place_order", "arguments": {"confirmation_id": cid}},
        ).json()
        assert order_res["result"].get("isError") is not True
        order_id = order_res["result"]["structuredContent"]["order_id"]

        # Re-using confirmation_id via MCP fails with isError=True
        dup_res = _mcp_rpc(
            client,
            tok,
            "tools/call",
            {"name": "place_order", "arguments": {"confirmation_id": cid}},
        ).json()
        assert dup_res["result"].get("isError") is True

        track_res = _mcp_rpc(
            client, tok, "tools/call", {"name": "track_order", "arguments": {"order_id": order_id}}
        ).json()
        assert track_res["result"]["structuredContent"]["status"] == "PLACED"

        cancel_res = _mcp_rpc(
            client, tok, "tools/call", {"name": "cancel_order", "arguments": {"order_id": order_id}}
        ).json()
        assert cancel_res["result"]["structuredContent"]["status"] == "CANCELLED"
