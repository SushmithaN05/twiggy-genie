"""Delivery ETA calculations using city-centroid user coordinates."""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Iterable, Sequence

from app.config import AVG_DELIVERY_SPEED_KMH, MIN_TRAVEL_MINUTES

_EARTH_RADIUS_KM = 6371.0


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Great-circle distance between two lat/lng points in kilometres."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lng2 - lng1)

    a = (
        math.sin(d_phi / 2) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    )
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    return _EARTH_RADIUS_KM * c


def compute_city_centroids(
    restaurants: Iterable[tuple[str, float, float]],
) -> dict[str, tuple[float, float]]:
    """Compute average (lat, lng) per city from restaurant coordinates."""
    buckets: dict[str, list[tuple[float, float]]] = defaultdict(list)
    for city, lat, lng in restaurants:
        buckets[city].append((lat, lng))

    centroids: dict[str, tuple[float, float]] = {}
    for city, coords in buckets.items():
        avg_lat = sum(c[0] for c in coords) / len(coords)
        avg_lng = sum(c[1] for c in coords) / len(coords)
        centroids[city] = (avg_lat, avg_lng)
    return centroids


_CITY_CENTROID_CACHE: dict[tuple[str, str], tuple[float, float]] = {}


def clear_city_centroid_cache() -> None:
    """Clear cached city centroids (called after re-seeding)."""
    _CITY_CENTROID_CACHE.clear()


def get_cached_city_centroid(session, city: str) -> tuple[float, float]:
    """Return average (lat, lng) for a city, cached per database URL."""
    from sqlalchemy import func, select

    from app.models import Restaurant

    bind = session.get_bind()
    db_key = str(bind.url)
    cache_key = (db_key, city)
    # Do not cache anonymous in-memory SQLite databases across tests.
    use_cache = db_key != "sqlite:///:memory:"
    if use_cache and cache_key in _CITY_CENTROID_CACHE:
        return _CITY_CENTROID_CACHE[cache_key]

    avg_lat, avg_lng = session.execute(
        select(func.avg(Restaurant.lat), func.avg(Restaurant.lng)).where(
            Restaurant.city == city
        )
    ).one()
    if avg_lat is None or avg_lng is None:
        return (0.0, 0.0)
    coords = (float(avg_lat), float(avg_lng))
    if use_cache:
        _CITY_CENTROID_CACHE[cache_key] = coords
    return coords


def get_cached_city_centroids(session, cities: Iterable[str]) -> dict[str, tuple[float, float]]:
    """Fetch centroids for multiple cities, hitting the DB only for uncached cities."""
    from sqlalchemy import func, select

    from app.models import Restaurant

    bind = session.get_bind()
    db_key = str(bind.url)
    use_cache = db_key != "sqlite:///:memory:"
    unique_cities = sorted(set(cities))
    result: dict[str, tuple[float, float]] = {}
    missing: list[str] = []

    for city in unique_cities:
        key = (db_key, city)
        if use_cache and key in _CITY_CENTROID_CACHE:
            result[city] = _CITY_CENTROID_CACHE[key]
        else:
            missing.append(city)

    if missing:
        rows = session.execute(
            select(Restaurant.city, func.avg(Restaurant.lat), func.avg(Restaurant.lng))
            .where(Restaurant.city.in_(missing))
            .group_by(Restaurant.city)
        ).all()
        for city, avg_lat, avg_lng in rows:
            coords = (float(avg_lat), float(avg_lng))
            result[city] = coords
            if use_cache:
                _CITY_CENTROID_CACHE[(db_key, city)] = coords

    return result


def estimate_travel_minutes(
    distance_km: float,
    speed_kmh: float = AVG_DELIVERY_SPEED_KMH,
) -> int:
    """Convert distance in km to travel time using AVG_DELIVERY_SPEED_KMH (24 km/h).

    Assumption: urban two-wheeler average speed of 24 km/h in Indian metro
    traffic, with a minimum 5-minute floor for pickup/parking/handover.
    """
    if speed_kmh <= 0:
        raise ValueError("speed_kmh must be positive")
    if distance_km < 0:
        raise ValueError("distance_km must be non-negative")
    raw_minutes = (distance_km / speed_kmh) * 60.0
    return max(MIN_TRAVEL_MINUTES, math.ceil(raw_minutes))


def estimate_eta_minutes(
    prep_minutes: Sequence[int] | int,
    restaurant_lat: float,
    restaurant_lng: float,
    user_lat: float,
    user_lng: float,
    speed_kmh: float = AVG_DELIVERY_SPEED_KMH,
) -> int:
    """ETA = slowest item's prep_minutes + distance-based travel minutes."""
    if isinstance(prep_minutes, int):
        slowest_prep = prep_minutes
    elif prep_minutes:
        slowest_prep = max(prep_minutes)
    else:
        raise ValueError("prep_minutes must contain at least one value")

    distance_km = haversine_km(restaurant_lat, restaurant_lng, user_lat, user_lng)
    travel_minutes = estimate_travel_minutes(distance_km, speed_kmh=speed_kmh)
    return slowest_prep + travel_minutes
