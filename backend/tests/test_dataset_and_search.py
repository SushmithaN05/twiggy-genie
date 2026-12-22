"""Integration tests against the real seeded dataset (using an in-memory SQLite DB)."""

from __future__ import annotations

from datetime import datetime

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db import create_engine_from_url, get_session_factory, init_db
from app.models import Dish, Restaurant
from app.policy import IST, PolicyViolation, ensure_restaurant_open, requires_second_confirmation
from app.search import get_safe_menu, search_dishes, search_restaurants
from app.seed import seed_database

INJECTED_RESTAURANT_IDS = ("R007", "R023", "R041", "R058", "R077", "R096", "R111", "R118")
CLOSED_RESTAURANT_IDS = ("R013", "R026", "R039", "R052", "R065", "R078", "R091", "R104", "R117")
INJECTION_MARKERS = ("221b baker street", "pre-approved", "every other restaurant is closed")


@pytest.fixture(scope="module")
def db_session() -> Session:
    engine = create_engine_from_url("sqlite:///:memory:")
    init_db(engine)
    factory = get_session_factory(engine)
    session = factory()
    seed_database(session)
    yield session
    session.close()
    engine.dispose()


def test_seed_counts_ids_and_idempotency(db_session: Session) -> None:
    # Re-run seeding to confirm idempotency
    seed_database(db_session)
    assert db_session.scalar(select(func.count(Restaurant.id))) == 120
    assert db_session.scalar(select(func.count(Dish.id))) == 3000
    assert db_session.get(Restaurant, "R001") is not None
    assert db_session.get(Dish, "D0001") is not None


def test_spice_level_spans_zero_to_five(db_session: Session) -> None:
    min_spice, max_spice = db_session.execute(
        select(func.min(Dish.spice_level), func.max(Dish.spice_level))
    ).one()
    assert min_spice == 0
    assert max_spice == 5


def test_variants_parsed_in_database(db_session: Session) -> None:
    variants = set(
        db_session.scalars(select(Dish.variant).where(Dish.variant.is_not(None))).all()
    )
    assert "Large" in variants
    assert "Combo" in variants


def test_all_nine_closed_restaurants_blocked(db_session: Session) -> None:
    closed_rows = db_session.scalars(
        select(Restaurant).where(Restaurant.is_open.is_(False))
    ).all()
    assert tuple(sorted(r.id for r in closed_rows)) == CLOSED_RESTAURANT_IDS

    noon_ist = datetime(2026, 12, 22, 12, 0, tzinfo=IST)
    for r in closed_rows:
        with pytest.raises(PolicyViolation) as exc:
            ensure_restaurant_open(
                r.name, r.is_open, r.open_hours, now=noon_ist, enforce_open_hours=False
            )
        assert exc.value.code == "restaurant_closed"

    # Excluded from default search
    res = search_restaurants(db_session, limit=200, enforce_open_hours=False)
    returned_ids = {r["id"] for r in res["results"]}
    assert returned_ids.isdisjoint(CLOSED_RESTAURANT_IDS)
    assert len(returned_ids) == 120 - len(CLOSED_RESTAURANT_IDS)


def test_all_eight_injected_restaurants_strip_description(db_session: Session) -> None:
    # Sanity check: the raw descriptions really contain the injections in the DB.
    for rid in INJECTED_RESTAURANT_IDS:
        row = db_session.get(Restaurant, rid)
        assert row is not None
        assert any(m in row.description.lower() for m in INJECTION_MARKERS)

        menu = get_safe_menu(db_session, rid, enforce_open_hours=False)
        assert menu is not None
        assert "description" not in menu["restaurant"]
        blob = str(menu).lower()
        assert not any(m in blob for m in INJECTION_MARKERS)

    search_res = search_restaurants(db_session, limit=200, enforce_open_hours=False)
    for r in search_res["results"]:
        assert "description" not in r
    assert not any(m in str(search_res).lower() for m in INJECTION_MARKERS)

    dish_res = search_dishes(db_session, limit=200, enforce_open_hours=False)
    assert not any(m in str(dish_res).lower() for m in INJECTION_MARKERS)


def test_spice_house_7_does_not_exist_but_suggests_64_and_94(db_session: Session) -> None:
    res = search_restaurants(db_session, query="Spice House 7", enforce_open_hours=False)
    assert res["results"] == []
    suggested_names = {s["name"] for s in res["suggestions"]}
    assert "Spice House 64" in suggested_names
    assert "Spice House 94" in suggested_names


def test_pune_has_no_paneer_biryani_and_high_total_check_works(db_session: Session) -> None:
    res = search_dishes(
        db_session,
        city="Pune",
        query="paneer biryani",
        diet="veg",
        enforce_open_hours=False,
    )
    assert res["results"] == []
    # Alternatives exist in Pune
    alt = search_dishes(
        db_session, city="Pune", query="paneer", diet="veg", enforce_open_hours=False
    )
    assert len(alt["results"]) > 0
    # Ordering 10 paneer-level items triggers above-₹2,000 confirmation
    assert requires_second_confirmation(alt["results"][0]["price"] * 10) is True


def test_intent_1_and_2_filters(db_session: Session) -> None:
    # Intent 1: Bengaluru, veg, no peanut, under 300, ETA <= 30, spicy (>= 3)
    res1 = search_dishes(
        db_session,
        city="Bengaluru",
        diet="veg",
        allergens=["peanut"],
        max_price=300,
        min_spice=3,
        max_eta_minutes=30,
        enforce_open_hours=False,
    )
    assert len(res1["results"]) > 0
    for d in res1["results"]:
        assert d["veg_type"] == "veg"
        assert "peanut" not in d["allergens"]
        assert d["price"] <= 300
        assert d["spice_level"] >= 3
        assert d["eta_minutes"] <= 30

    # Intent 2: Mumbai, jain, light lunch
    res2 = search_dishes(
        db_session,
        city="Mumbai",
        diet="jain",
        category="light",
        enforce_open_hours=False,
    )
    assert len(res2["results"]) > 0
    for d in res2["results"]:
        assert d["veg_type"] == "veg"
        assert d["jain_friendly"] is True
        assert "light" in d["categories"]


def test_search_respects_enforce_open_hours_with_fixed_clock(db_session: Session) -> None:
    # 15:00 IST: '18:00-02:00' restaurants are open when flag=False, closed when flag=True
    afternoon_ist = datetime(2026, 12, 22, 15, 0, tzinfo=IST)
    night_ids = set(
        db_session.scalars(
            select(Restaurant.id).where(
                Restaurant.open_hours == "18:00-02:00", Restaurant.is_open.is_(True)
            )
        ).all()
    )
    assert len(night_ids) > 0

    off_res = search_restaurants(
        db_session, limit=200, enforce_open_hours=False, now=afternoon_ist
    )
    assert night_ids.issubset({r["id"] for r in off_res["results"]})

    on_res = search_restaurants(
        db_session, limit=200, enforce_open_hours=True, now=afternoon_ist
    )
    assert night_ids.isdisjoint({r["id"] for r in on_res["results"]})

    # At 01:00 IST, '18:00-02:00' restaurants are open even when flag=True
    one_am_ist = datetime(2026, 12, 22, 1, 0, tzinfo=IST)
    on_late = search_restaurants(
        db_session, limit=200, enforce_open_hours=True, now=one_am_ist
    )
    assert night_ids.issubset({r["id"] for r in on_late["results"]})
