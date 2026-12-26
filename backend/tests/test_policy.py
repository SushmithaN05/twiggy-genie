"""Unit tests for safety, diet, allergen, open-hours, budget, and order status rules."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.policy import (
    IST,
    PolicyViolation,
    can_accept_orders,
    compute_cart_hash,
    derive_order_status,
    ensure_diet_allowed,
    ensure_no_allergens,
    ensure_restaurant_open,
    ensure_within_budget,
    extract_request_budget,
    find_allergen_conflicts,
    is_diet_allowed,
    is_within_open_hours,
    requires_second_confirmation,
    resolve_budget,
    user_allows_over_budget,
)


class TestAllergens:
    def test_exact_and_alias_matching(self) -> None:
        assert find_allergen_conflicts(["peanut", "dairy"], ["peanuts"]) == ["peanut"]
        assert find_allergen_conflicts(["tree_nut"], ["tree nuts"]) == ["tree_nut"]
        assert find_allergen_conflicts(["egg"], ["eggs"]) == ["egg"]
        assert find_allergen_conflicts(["soy"], ["dairy", "peanut"]) == []

    def test_ensure_no_allergens_blocks_conflict(self) -> None:
        with pytest.raises(PolicyViolation) as exc:
            ensure_no_allergens("Peanut Chikki", ["peanut"], ["peanut"])
        assert exc.value.code == "allergen_conflict"

    def test_ensure_no_allergens_allows_safe_dish(self) -> None:
        ensure_no_allergens("Idli Sambar", [], ["peanut", "shellfish"])


class TestDietRules:
    @pytest.mark.parametrize(
        "diet,veg_type,jain_friendly,expected",
        [
            ("veg", "veg", False, True),
            ("veg", "veg", True, True),
            ("veg", "egg", False, False),
            ("veg", "nonveg", False, False),
            ("jain", "veg", True, True),
            ("jain", "veg", False, False),
            ("jain", "egg", True, False),
            ("jain", "nonveg", True, False),
            ("eggetarian", "veg", False, True),
            ("eggetarian", "egg", False, True),
            ("eggetarian", "nonveg", False, False),
            ("nonveg", "veg", False, True),
            ("nonveg", "egg", False, True),
            ("nonveg", "nonveg", False, True),
        ],
    )
    def test_diet_matrix(
        self, diet: str, veg_type: str, jain_friendly: bool, expected: bool
    ) -> None:
        assert is_diet_allowed(diet, veg_type, jain_friendly) is expected

    def test_ensure_diet_allowed_raises(self) -> None:
        with pytest.raises(PolicyViolation) as exc:
            ensure_diet_allowed("Masala Dosa", "jain", "veg", False)
        assert exc.value.code == "diet_violation"


class TestOpenHoursAndFlag:
    def _ist(self, hour: int, minute: int) -> datetime:
        return datetime(2026, 12, 22, hour, minute, tzinfo=IST)

    def test_daytime_window_ist(self) -> None:
        assert is_within_open_hours("10:00-23:00", self._ist(9, 59)) is False
        assert is_within_open_hours("10:00-23:00", self._ist(10, 0)) is True
        assert is_within_open_hours("10:00-23:00", self._ist(22, 59)) is True
        assert is_within_open_hours("10:00-23:00", self._ist(23, 0)) is False

    def test_midnight_crossing_window_ist(self) -> None:
        assert is_within_open_hours("18:00-02:00", self._ist(17, 59)) is False
        assert is_within_open_hours("18:00-02:00", self._ist(18, 0)) is True
        assert is_within_open_hours("18:00-02:00", self._ist(23, 30)) is True
        assert is_within_open_hours("18:00-02:00", self._ist(0, 15)) is True
        assert is_within_open_hours("18:00-02:00", self._ist(1, 59)) is True
        assert is_within_open_hours("18:00-02:00", self._ist(2, 0)) is False
        assert is_within_open_hours("18:00-02:00", self._ist(12, 0)) is False

    def test_is_open_false_always_blocked_with_flag_off_and_on(self, monkeypatch) -> None:
        noon = self._ist(12, 0)
        for flag_val in ("false", "true"):
            monkeypatch.setenv("ENFORCE_OPEN_HOURS", flag_val)
            allowed, reason = can_accept_orders(is_open=False, open_hours="10:00-23:00", now=noon)
            assert allowed is False
            assert reason == "restaurant_closed"
            with pytest.raises(PolicyViolation) as exc:
                ensure_restaurant_open("Closed Spot", False, "10:00-23:00", now=noon)
            assert exc.value.code == "restaurant_closed"

    def test_enforce_open_hours_default_false_allows_outside_hours(self, monkeypatch) -> None:
        monkeypatch.delenv("ENFORCE_OPEN_HOURS", raising=False)
        three_am = self._ist(3, 0)
        allowed, reason = can_accept_orders(
            is_open=True, open_hours="10:00-23:00", now=three_am
        )
        assert allowed is True
        assert reason is None

    def test_enforce_open_hours_true_blocks_outside_hours(self, monkeypatch) -> None:
        monkeypatch.setenv("ENFORCE_OPEN_HOURS", "true")
        three_am = self._ist(3, 0)
        allowed, reason = can_accept_orders(
            is_open=True, open_hours="10:00-23:00", now=three_am
        )
        assert allowed is False
        assert reason == "outside_open_hours"
        with pytest.raises(PolicyViolation) as exc:
            ensure_restaurant_open("Night Owl", True, "18:00-02:00", now=self._ist(12, 0))
        assert exc.value.code == "outside_open_hours"

    def test_enforce_open_hours_true_allows_inside_midnight_window(self, monkeypatch) -> None:
        monkeypatch.setenv("ENFORCE_OPEN_HOURS", "true")
        allowed, reason = can_accept_orders(
            is_open=True, open_hours="18:00-02:00", now=self._ist(1, 30)
        )
        assert allowed is True
        assert reason is None


class TestBudgetAndConfirmation:
    def test_resolve_budget(self) -> None:
        assert resolve_budget(300, 500) == 300
        assert resolve_budget(None, 500) == 500
        assert resolve_budget(None, None) is None

    def test_extract_request_budget_and_override_phrase(self) -> None:
        assert extract_request_budget("order something spicy under 300") == 300
        assert extract_request_budget("dessert below ₹150 please") == 150
        assert extract_request_budget("budget of Rs. 450") == 450
        assert extract_request_budget("up to INR 2,500") == 2500
        assert extract_request_budget("make it two") is None
        assert extract_request_budget("something nice") is None
        assert user_allows_over_budget("increase my budget to 700") is True
        assert user_allows_over_budget("make it two") is False

    def test_ensure_within_budget(self) -> None:
        ensure_within_budget(300, request_budget=300, profile_budget=500)
        with pytest.raises(PolicyViolation) as exc:
            ensure_within_budget(301, request_budget=300, profile_budget=500)
        assert exc.value.code == "budget_exceeded"
        with pytest.raises(PolicyViolation):
            ensure_within_budget(501, request_budget=None, profile_budget=500)

    def test_second_confirmation_threshold(self) -> None:
        assert requires_second_confirmation(2000) is False
        assert requires_second_confirmation(2001) is True
        assert requires_second_confirmation(3500) is True

    def test_cart_hash_deterministic_and_sensitive(self) -> None:
        h1 = compute_cart_hash([("D0002", 1, 200), ("D0001", 2, 100)])
        h2 = compute_cart_hash([("D0001", 2, 100), ("D0002", 1, 200)])
        h3 = compute_cart_hash([("D0001", 3, 100), ("D0002", 1, 200)])
        assert h1 == h2
        assert h1 != h3


class TestOrderStatusDerivation:
    def test_lifecycle_progression_and_cancel(self) -> None:
        placed = datetime(2026, 12, 22, 12, 0, 0, tzinfo=timezone.utc)
        assert derive_order_status(placed, now=placed + timedelta(seconds=0)) == "PLACED"
        assert derive_order_status(placed, now=placed + timedelta(seconds=19)) == "PLACED"
        assert derive_order_status(placed, now=placed + timedelta(seconds=20)) == "ACCEPTED"
        assert derive_order_status(placed, now=placed + timedelta(seconds=60)) == "PREPARING"
        assert (
            derive_order_status(placed, now=placed + timedelta(seconds=120))
            == "OUT_FOR_DELIVERY"
        )
        assert derive_order_status(placed, now=placed + timedelta(seconds=180)) == "DELIVERED"
        assert (
            derive_order_status(
                placed,
                cancelled_at=placed + timedelta(seconds=10),
                now=placed + timedelta(seconds=200),
            )
            == "CANCELLED"
        )
