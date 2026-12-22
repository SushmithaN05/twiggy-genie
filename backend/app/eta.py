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
