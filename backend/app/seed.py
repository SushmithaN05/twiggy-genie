"""Idempotent database seeder preserving exact dataset IDs (R001-R120, D0001-D3000)."""

from __future__ import annotations

import json
from pathlib import Path

from sqlalchemy.orm import Session

from app.categories import parse_variant
from app.config import DATA_DIR
from app.db import get_engine, get_session_factory, init_db
from app.models import Dish, Restaurant


def seed_database(session: Session, data_dir: Path = DATA_DIR) -> tuple[int, int]:
    """Seed restaurants and dishes idempotently. Returns (restaurant_count, dish_count)."""
    restaurants_path = data_dir / "restaurants.json"
    dishes_path = data_dir / "dishes.json"

    with restaurants_path.open("r", encoding="utf-8") as f:
        raw_restaurants = json.load(f)
    with dishes_path.open("r", encoding="utf-8") as f:
        raw_dishes = json.load(f)

    for r in raw_restaurants:
        obj = Restaurant(
            id=r["id"],
            name=r["name"],
            city=r["city"],
            cuisine=r["cuisine"],
            description=r.get("description", ""),
            lat=float(r["lat"]),
            lng=float(r["lng"]),
            rating=float(r["rating"]),
            open_hours=r["open_hours"],
            is_open=bool(r["is_open"]),
            price_band=int(r["price_band"]),
        )
        session.merge(obj)

    # Flush restaurants first so FK checks pass on Postgres and SQLite.
    session.flush()

    for d in raw_dishes:
        base_name, variant = parse_variant(d["name"])
        obj = Dish(
            id=d["id"],
            restaurant_id=d["restaurant_id"],
            name=d["name"],
            base_name=base_name,
            variant=variant,
            veg_type=d["veg_type"],
            jain_friendly=bool(d["jain_friendly"]),
            spice_level=int(d["spice_level"]),
            allergens=list(d.get("allergens", [])),
            price=int(d["price"]),
            prep_minutes=int(d["prep_minutes"]),
            rating=float(d["rating"]),
        )
        session.merge(obj)

    session.commit()
    return len(raw_restaurants), len(raw_dishes)


def main() -> None:
    engine = get_engine()
    init_db(engine)
    session_factory = get_session_factory(engine)
    with session_factory() as session:
        rest_count, dish_count = seed_database(session)
    print(f"Seeded {rest_count} restaurants and {dish_count} dishes successfully.")


if __name__ == "__main__":
    main()
