"""Unit tests for ETA math and dish variant/category helpers."""

from __future__ import annotations

import pytest

from app.categories import infer_categories, matches_category, parse_variant
from app.config import AVG_DELIVERY_SPEED_KMH, MIN_TRAVEL_MINUTES
from app.eta import (
    compute_city_centroids,
    estimate_eta_minutes,
    estimate_travel_minutes,
    haversine_km,
)


def test_speed_constant_is_positive_single_value() -> None:
    assert AVG_DELIVERY_SPEED_KMH == 24.0


def test_haversine_and_travel_minutes() -> None:
    assert haversine_km(12.9716, 77.5946, 12.9716, 77.5946) == pytest.approx(0.0)
    # 0 km uses minimum handover floor
    assert estimate_travel_minutes(0.0) == MIN_TRAVEL_MINUTES
    # 12 km at 24 km/h = 30 minutes
    assert estimate_travel_minutes(12.0, speed_kmh=24.0) == 30
    # 4.1 km at 24 km/h = 10.25 min -> ceil 11 min
    assert estimate_travel_minutes(4.1, speed_kmh=24.0) == 11


def test_eta_uses_slowest_item_prep_plus_travel() -> None:
    eta = estimate_eta_minutes(
        [10, 25, 15],
        restaurant_lat=12.9716,
        restaurant_lng=77.5946,
        user_lat=12.9716,
        user_lng=77.5946,
    )
    assert eta == 25 + MIN_TRAVEL_MINUTES


def test_compute_city_centroids() -> None:
    centroids = compute_city_centroids(
        [
            ("Bengaluru", 12.0, 77.0),
            ("Bengaluru", 14.0, 79.0),
            ("Pune", 18.5, 73.8),
        ]
    )
    assert centroids["Bengaluru"] == pytest.approx((13.0, 78.0))
    assert centroids["Pune"] == pytest.approx((18.5, 73.8))


def test_parse_variant() -> None:
    assert parse_variant("Masala Dosa (Large)") == ("Masala Dosa", "Large")
    assert parse_variant("Paneer Biryani (Combo)") == ("Paneer Biryani", "Combo")
    assert parse_variant("Idli Sambar") == ("Idli Sambar", None)


def test_infer_categories() -> None:
    assert "dessert" in infer_categories("Gulab Jamun (Regular)", "Desserts")
    assert "dessert" in infer_categories("Chocolate Brownie", "North Indian")
    assert "light" in infer_categories("Quinoa Salad (Regular)", "Healthy")
    assert "light" not in infer_categories("Quinoa Salad (Large)", "Healthy")
    assert "light" not in infer_categories("Idli Sambar (Combo)", "South Indian")
    assert matches_category("Idli Sambar", "South Indian", "lunch") is True
    assert matches_category("Sprouts Chaat", "Healthy", "light") is True
