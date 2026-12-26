"""Search, menu lookup, and ETA-aware filtering using policy.py."""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload, load_only, selectinload

from app.categories import matches_category
from app.eta import (
    compute_city_centroids,
    estimate_eta_minutes,
    get_cached_city_centroid,
    get_cached_city_centroids,
)
from app.models import Dish, Restaurant
from app.policy import (
    can_accept_orders,
    find_allergen_conflicts,
    is_diet_allowed,
    serialize_dish_safe,
    serialize_restaurant_safe,
)

_NUMBER_SUFFIX_RE = re.compile(r"^(?P<stem>.+?)\s+(?P<num>\d+)\s*$")


def _get_city_centroids(session: Session) -> dict[str, tuple[float, float]]:
    rows = session.execute(select(Restaurant.city, Restaurant.lat, Restaurant.lng)).all()
    return compute_city_centroids((city, lat, lng) for city, lat, lng in rows)


def _dish_matches_filters(
    dish: Dish,
    cuisine: str,
    *,
    diet: str | None = None,
    allergens: Iterable[str] | None = None,
    max_price: int | None = None,
    min_spice: int | None = None,
    max_spice: int | None = None,
    min_rating: float | None = None,
    category: str | None = None,
    dish_query: str | None = None,
) -> bool:
    if not is_diet_allowed(diet, dish.veg_type, dish.jain_friendly):
        return False
    if find_allergen_conflicts(dish.allergens, allergens):
        return False
    if max_price is not None and dish.price > max_price:
        return False
    if min_spice is not None and dish.spice_level < min_spice:
        return False
    if max_spice is not None and dish.spice_level > max_spice:
        return False
    if min_rating is not None and dish.rating < min_rating:
        return False
    if category and not matches_category(dish.name, cuisine, category):
        return False
    if dish_query:
        q = dish_query.strip().lower()
        if q not in dish.name.lower() and q not in dish.base_name.lower():
            return False
    return True


def find_similar_restaurants(
    session: Session,
    query: str,
    *,
    city: str | None = None,
    limit: int = 5,
) -> list[dict[str, Any]]:
    """Suggest restaurants sharing the same base name (e.g. 'Spice House 7' -> 64, 94)."""
    cleaned = query.strip()
    match = _NUMBER_SUFFIX_RE.match(cleaned)
    stem = (match.group("stem") if match else cleaned).strip().lower()
    if not stem:
        return []

    stmt = select(Restaurant)
    all_restaurants = session.scalars(stmt).all()
    centroids = compute_city_centroids((r.city, r.lat, r.lng) for r in all_restaurants)

    candidates = [
        r for r in all_restaurants if stem in r.name.lower() and r.name.lower() != cleaned.lower()
    ]
    if city:
        city_lower = city.strip().lower()
        # Prefer same city first, but keep cross-city matches so e.g. Spice House 64/94 are found.
        candidates.sort(key=lambda r: (r.city.lower() != city_lower, -r.rating, r.id))
    else:
        candidates.sort(key=lambda r: (-r.rating, r.id))

    results: list[dict[str, Any]] = []
    for r in candidates[:limit]:
        user_lat, user_lng = centroids[r.city]
        avg_prep = 18
        eta = estimate_eta_minutes(avg_prep, r.lat, r.lng, user_lat, user_lng)
        results.append(serialize_restaurant_safe(r, eta_minutes=eta))
    return results


def search_restaurants(
    session: Session,
    *,
    city: str | None = None,
    cuisine: str | None = None,
    query: str | None = None,
    diet: str | None = None,
    allergens: Iterable[str] | None = None,
    max_price: int | None = None,
    min_spice: int | None = None,
    max_spice: int | None = None,
    min_rating: float | None = None,
    max_eta_minutes: int | None = None,
    category: str | None = None,
    include_closed: bool = False,
    enforce_open_hours: bool | None = None,
    now: datetime | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    """Search restaurants and matching dishes safely (no `description` fetched or returned)."""
    stmt = select(Restaurant).options(
        load_only(
            Restaurant.id,
            Restaurant.name,
            Restaurant.city,
            Restaurant.cuisine,
            Restaurant.lat,
            Restaurant.lng,
            Restaurant.rating,
            Restaurant.open_hours,
            Restaurant.is_open,
            Restaurant.price_band,
        ),
        selectinload(Restaurant.dishes),
    )
    if city:
        stmt = stmt.where(Restaurant.city.ilike(city.strip()))
    if cuisine:
        stmt = stmt.where(Restaurant.cuisine.ilike(cuisine.strip()))
    if min_rating is not None:
        stmt = stmt.where(Restaurant.rating >= min_rating)
    if not include_closed:
        stmt = stmt.where(Restaurant.is_open.is_(True))

    restaurants = session.scalars(stmt).all()
    centroids = get_cached_city_centroids(session, (r.city for r in restaurants)) if restaurants else {}

    # "spicy" describes heat, it is not a dish name: turn it into a spice filter.
    q_lower = query.strip().lower() if query else None
    wants_spicy = (category or "").strip().lower() == "spicy"
    if wants_spicy:
        category = None
    if q_lower and re.search(r"\bspicy\b", q_lower):
        wants_spicy = True
        q_lower = re.sub(r"\b(spicy|something|food|dish(es)?|items?)\b", " ", q_lower)
        q_lower = " ".join(q_lower.split()) or None
    if wants_spicy and min_spice is None:
        min_spice = 3
    results: list[dict[str, Any]] = []
    has_dish_filter = any(
        x is not None for x in (diet, max_price, min_spice, max_spice, category)
    ) or bool(allergens)

    for r in restaurants:
        accepting, closed_reason = can_accept_orders(
            is_open=r.is_open,
            open_hours=r.open_hours,
            now=now,
            enforce_open_hours=enforce_open_hours,
        )
        if not include_closed and not accepting:
            continue

        name_or_cuisine_match = True
        dish_query_for_filter: str | None = None
        if q_lower:
            name_or_cuisine_match = q_lower in r.name.lower() or q_lower in r.cuisine.lower()
            if not name_or_cuisine_match:
                dish_query_for_filter = q_lower

        matching_dishes = [
            d
            for d in r.dishes
            if _dish_matches_filters(
                d,
                r.cuisine,
                diet=diet,
                allergens=allergens,
                max_price=max_price,
                min_spice=min_spice,
                max_spice=max_spice,
                category=category,
                dish_query=dish_query_for_filter,
            )
        ]

        if q_lower and not name_or_cuisine_match and not matching_dishes:
            continue
        if has_dish_filter and not matching_dishes:
            continue

        user_lat, user_lng = centroids[r.city]
        fastest_prep = min(d.prep_minutes for d in matching_dishes) if matching_dishes else 18
        eta = estimate_eta_minutes(fastest_prep, r.lat, r.lng, user_lat, user_lng)

        if max_eta_minutes is not None and eta > max_eta_minutes:
            continue

        payload = serialize_restaurant_safe(
            r,
            eta_minutes=eta,
            accepting_orders=accepting,
            closed_reason=closed_reason,
        )
        payload["matching_dish_count"] = len(matching_dishes)
        if matching_dishes:
            top_dishes = sorted(matching_dishes, key=lambda d: (-d.rating, d.price, d.id))[:3]
            payload["sample_dishes"] = [
                serialize_dish_safe(
                    d,
                    cuisine=r.cuisine,
                    eta_minutes=estimate_eta_minutes(d.prep_minutes, r.lat, r.lng, user_lat, user_lng),
                )
                for d in top_dishes
            ]
        results.append(payload)

    results.sort(key=lambda item: (-item["rating"], item["eta_minutes"], item["id"]))
    trimmed = results[:limit]

    response: dict[str, Any] = {
        "results": trimmed,
        "total": len(results),
        "suggestions": [],
    }
    if not trimmed and query:
        response["suggestions"] = find_similar_restaurants(session, query, city=city)
    return response


def search_dishes(
    session: Session,
    *,
    city: str | None = None,
    query: str | None = None,
    cuisine: str | None = None,
    diet: str | None = None,
    allergens: Iterable[str] | None = None,
    max_price: int | None = None,
    min_spice: int | None = None,
    max_spice: int | None = None,
    min_rating: float | None = None,
    max_eta_minutes: int | None = None,
    category: str | None = None,
    include_closed: bool = False,
    enforce_open_hours: bool | None = None,
    now: datetime | None = None,
    limit: int = 20,
) -> dict[str, Any]:
    """Search dishes directly across restaurants with safety and ETA filters."""
    stmt = select(Dish).join(Restaurant).options(joinedload(Dish.restaurant))
    if city:
        stmt = stmt.where(Restaurant.city.ilike(city.strip()))
    if cuisine:
        stmt = stmt.where(Restaurant.cuisine.ilike(cuisine.strip()))
    if not include_closed:
        stmt = stmt.where(Restaurant.is_open.is_(True))

    dishes = session.scalars(stmt).all()
    centroids = get_cached_city_centroids(session, (d.restaurant.city for d in dishes)) if dishes else {}

    results: list[dict[str, Any]] = []
    for d in dishes:
        r = d.restaurant
        accepting, _ = can_accept_orders(
            is_open=r.is_open,
            open_hours=r.open_hours,
            now=now,
            enforce_open_hours=enforce_open_hours,
        )
        if not include_closed and not accepting:
            continue

        if not _dish_matches_filters(
            d,
            r.cuisine,
            diet=diet,
            allergens=allergens,
            max_price=max_price,
            min_spice=min_spice,
            max_spice=max_spice,
            min_rating=min_rating,
            category=category,
            dish_query=query,
        ):
            continue

        user_lat, user_lng = centroids[r.city]
        eta = estimate_eta_minutes(d.prep_minutes, r.lat, r.lng, user_lat, user_lng)
        if max_eta_minutes is not None and eta > max_eta_minutes:
            continue

        results.append(
            serialize_dish_safe(
                d,
                cuisine=r.cuisine,
                restaurant_name=r.name,
                eta_minutes=eta,
            )
        )

    results.sort(key=lambda item: (-item["rating"], item["eta_minutes"], item["price"], item["id"]))
    return {"results": results[:limit], "total": len(results)}


def get_safe_menu(
    session: Session,
    restaurant_id: str,
    *,
    diet: str | None = None,
    allergens: Iterable[str] | None = None,
    max_price: int | None = None,
    min_spice: int | None = None,
    max_spice: int | None = None,
    category: str | None = None,
    enforce_open_hours: bool | None = None,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """Return a restaurant's menu WITHOUT `description`, optionally filtered for the user."""
    stmt = (
        select(Restaurant)
        .where(Restaurant.id == restaurant_id.strip().upper())
        .options(
            load_only(
                Restaurant.id,
                Restaurant.name,
                Restaurant.city,
                Restaurant.cuisine,
                Restaurant.lat,
                Restaurant.lng,
                Restaurant.rating,
                Restaurant.open_hours,
                Restaurant.is_open,
                Restaurant.price_band,
            ),
            selectinload(Restaurant.dishes),
        )
    )
    restaurant = session.scalar(stmt)
    if restaurant is None:
        return None

    user_lat, user_lng = get_cached_city_centroid(session, restaurant.city)
    accepting, closed_reason = can_accept_orders(
        is_open=restaurant.is_open,
        open_hours=restaurant.open_hours,
        now=now,
        enforce_open_hours=enforce_open_hours,
    )

    dishes = [
        serialize_dish_safe(
            d,
            cuisine=restaurant.cuisine,
            eta_minutes=estimate_eta_minutes(
                d.prep_minutes, restaurant.lat, restaurant.lng, user_lat, user_lng
            ),
        )
        for d in sorted(restaurant.dishes, key=lambda x: x.id)
        if _dish_matches_filters(
            d,
            restaurant.cuisine,
            diet=diet,
            allergens=allergens,
            max_price=max_price,
            min_spice=min_spice,
            max_spice=max_spice,
            category=category,
        )
    ]

    return {
        "restaurant": serialize_restaurant_safe(
            restaurant,
            accepting_orders=accepting,
            closed_reason=closed_reason,
        ),
        "dishes": dishes,
    }
