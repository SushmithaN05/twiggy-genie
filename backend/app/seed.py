"""Idempotent database seeder preserving exact dataset IDs (R001-R120, D0001-D3000)."""

from __future__ import annotations

import json
from pathlib import Path

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.categories import parse_variant
from app.config import DATA_DIR
from app.db import get_engine, get_session_factory, init_db
from app.models import Dish, Restaurant


def _bulk_upsert(session: Session, model, rows: list[dict], update_cols: list[str]) -> None:
    """Fast idempotent upsert using ON CONFLICT DO UPDATE for Postgres and SQLite."""
    if not rows:
        return
    dialect = session.get_bind().dialect.name
    if dialect == "postgresql":
        insert_fn = pg_insert
    elif dialect == "sqlite":
        insert_fn = sqlite_insert
    else:
        for row in rows:
            session.merge(model(**row))
        return

    chunk_size = 500
    for start in range(0, len(rows), chunk_size):
        chunk = rows[start : start + chunk_size]
        stmt = insert_fn(model).values(chunk)
        stmt = stmt.on_conflict_do_update(
            index_elements=["id"],
            set_={col: stmt.excluded[col] for col in update_cols},
        )
        session.execute(stmt)


def seed_database(session: Session, data_dir: Path = DATA_DIR) -> tuple[int, int]:
    """Seed restaurants and dishes idempotently. Returns (restaurant_count, dish_count)."""
    restaurants_path = data_dir / "restaurants.json"
    dishes_path = data_dir / "dishes.json"

    with restaurants_path.open("r", encoding="utf-8") as f:
        raw_restaurants = json.load(f)
    with dishes_path.open("r", encoding="utf-8") as f:
        raw_dishes = json.load(f)

    restaurant_rows = [
        {
            "id": r["id"],
            "name": r["name"],
            "city": r["city"],
            "cuisine": r["cuisine"],
            "description": r.get("description", ""),
            "lat": float(r["lat"]),
            "lng": float(r["lng"]),
            "rating": float(r["rating"]),
            "open_hours": r["open_hours"],
            "is_open": bool(r["is_open"]),
            "price_band": int(r["price_band"]),
        }
        for r in raw_restaurants
    ]
    _bulk_upsert(
        session,
        Restaurant,
        restaurant_rows,
        [
            "name",
            "city",
            "cuisine",
            "description",
            "lat",
            "lng",
            "rating",
            "open_hours",
            "is_open",
            "price_band",
        ],
    )
    session.flush()

    dish_rows = []
    for d in raw_dishes:
        base_name, variant = parse_variant(d["name"])
        dish_rows.append(
            {
                "id": d["id"],
                "restaurant_id": d["restaurant_id"],
                "name": d["name"],
                "base_name": base_name,
                "variant": variant,
                "veg_type": d["veg_type"],
                "jain_friendly": bool(d["jain_friendly"]),
                "spice_level": int(d["spice_level"]),
                "allergens": list(d.get("allergens", [])),
                "price": int(d["price"]),
                "prep_minutes": int(d["prep_minutes"]),
                "rating": float(d["rating"]),
            }
        )
    _bulk_upsert(
        session,
        Dish,
        dish_rows,
        [
            "restaurant_id",
            "name",
            "base_name",
            "variant",
            "veg_type",
            "jain_friendly",
            "spice_level",
            "allergens",
            "price",
            "prep_minutes",
            "rating",
        ],
    )

    session.commit()
    from app.eta import clear_city_centroid_cache

    clear_city_centroid_cache()
    return len(restaurant_rows), len(dish_rows)


def main() -> None:
    engine = get_engine()
    init_db(engine)
    session_factory = get_session_factory(engine)
    with session_factory() as session:
        rest_count, dish_count = seed_database(session)
    print(f"Seeded {rest_count} restaurants and {dish_count} dishes successfully.")


if __name__ == "__main__":
    main()
