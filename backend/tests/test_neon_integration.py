"""Live Neon Postgres integration tests (run with: pytest -m neon)."""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import delete, func, select

from app.auth import create_eval_user_and_token, update_user_profile
from app.commerce import (
    CommerceError,
    add_to_cart,
    cancel_order,
    place_order,
    preview_order,
    track_order,
    view_cart,
)
from app.db import get_engine, get_session_factory, init_db
from app.models import Dish, Order, Restaurant, User
from app.policy import PolicyViolation

pytestmark = pytest.mark.neon


def _log(t0: float, msg: str) -> None:
    print(f"[neon +{time.perf_counter() - t0:5.1f}s] {msg}", flush=True)


def _find_safe_veg_dish(session) -> Dish:
    stmt = (
        select(Dish)
        .join(Restaurant)
        .where(Restaurant.is_open.is_(True), Dish.veg_type == "veg", Dish.price <= 400)
        .order_by(Dish.id)
        .limit(50)
    )
    for d in session.scalars(stmt).all():
        if "peanut" not in (d.allergens or []) and "soy" not in (d.allergens or []):
            return d
    raise AssertionError("No safe veg dish found in Neon Postgres")


def test_neon_concurrency_isolation_and_invalidation() -> None:
    t0 = time.perf_counter()
    engine = get_engine()
    assert engine.dialect.name == "postgresql", "Expected live Neon Postgres DATABASE_URL"
    _log(t0, "init_db")
    init_db(engine)
    factory = get_session_factory(engine)

    created_user_ids: list[str] = []
    try:
        with factory() as s:
            dish_id = _find_safe_veg_dish(s).id
            _log(t0, f"dish={dish_id}, creating users")
            user_a, _tok_a = create_eval_user_and_token(
                s, diet="veg", allergens=["peanut"], city="Bengaluru", budget=2000
            )
            user_b, _tok_b = create_eval_user_and_token(
                s, diet="veg", allergens=[], city="Bengaluru", budget=2000
            )
            user_a_id = user_a.id
            user_b_id = user_b.id
            created_user_ids.extend([user_a_id, user_b_id])

            # 1) Add dish to user A's cart and preview
            _log(t0, "add_to_cart + preview_order A")
            add_to_cart(s, user_a, dish_id=dish_id, quantity=1)
            prev = preview_order(s, user_a)
            cid = prev["confirmation_id"]

            # 2) User B cannot see A's cart or consume A's confirmation
            _log(t0, "cross-user isolation")
            assert view_cart(s, user_b)["items"] == []
            add_to_cart(s, user_b, dish_id=dish_id, quantity=1)
            with pytest.raises(PolicyViolation) as exc_cross:
                place_order(s, user_b, confirmation_id=cid)
            assert exc_cross.value.code == "confirmation_invalid"
            s.rollback()

        # 3) TWO SIMULTANEOUS place_order calls on Neon with the SAME confirmation_id
        _log(t0, "simultaneous place_order x2")
        barrier = threading.Barrier(2)

        def _attempt(idx: int) -> tuple[str, object]:
            with factory() as worker_session:
                worker_user = worker_session.get(User, user_a_id)
                assert worker_user is not None
                _log(t0, f"t{idx} ready at barrier")
                barrier.wait(timeout=45)
                try:
                    res = place_order(worker_session, worker_user, confirmation_id=cid)
                    _log(t0, f"t{idx} -> ok")
                    return ("ok", res)
                except (PolicyViolation, CommerceError) as exc:
                    _log(t0, f"t{idx} -> err:{exc.code}")
                    return ("err", exc.code)

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(_attempt, range(2)))

        statuses = sorted(o[0] for o in outcomes)
        assert statuses == ["err", "ok"], f"Expected exactly 1 ok and 1 err, got {outcomes}"
        order_id = next(o[1]["order_id"] for o in outcomes if o[0] == "ok")

        with factory() as s:
            user_a = s.get(User, user_a_id)
            user_b = s.get(User, user_b_id)
            assert user_a is not None and user_b is not None

            order_count = s.scalar(
                select(func.count(Order.id)).where(Order.user_id == user_a_id)
            )
            assert order_count == 1

            # 4) User B cannot track or cancel A's order
            _log(t0, "track/cancel isolation")
            with pytest.raises(CommerceError) as exc_track:
                track_order(s, user_b, order_id)
            assert exc_track.value.status_code == 404
            with pytest.raises(CommerceError) as exc_cancel:
                cancel_order(s, user_b, order_id)
            assert exc_cancel.value.status_code == 404

            # 5) Changing cart after preview fails on Neon
            _log(t0, "cart change invalidation")
            add_to_cart(s, user_a, dish_id=dish_id, quantity=1)
            prev_cart = preview_order(s, user_a)
            add_to_cart(s, user_a, dish_id=dish_id, quantity=1)
            with pytest.raises(PolicyViolation) as exc_cart:
                place_order(s, user_a, confirmation_id=prev_cart["confirmation_id"])
            assert exc_cart.value.code == "cart_changed"

            # 6) Changing profile allergens after preview fails on Neon
            _log(t0, "allergen change invalidation")
            prev_alg = preview_order(s, user_a)
            update_user_profile(s, user_a, allergens=["peanut", "soy"])
            with pytest.raises(PolicyViolation) as exc_alg:
                place_order(s, user_a, confirmation_id=prev_alg["confirmation_id"])
            assert exc_alg.value.code == "allergens_changed"
            _log(t0, "DONE")

    finally:
        if created_user_ids:
            with factory() as cleanup:
                # Cascades delete auth_tokens, carts, cart_items, confirmations, orders, order_items
                cleanup.execute(delete(User).where(User.id.in_(created_user_ids)))
                cleanup.commit()
        engine.dispose()
