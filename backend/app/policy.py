"""Single source of truth for all safety, diet, allergen, open-hours, and budget rules.

Every API endpoint and MCP tool MUST call these checks in backend code rather than
relying on LLM prompts.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Sequence
from datetime import datetime, time, timezone
from typing import Any
from zoneinfo import ZoneInfo

from app.categories import infer_categories, parse_variant
from app.config import (
    ORDER_ACCEPTED_SECONDS,
    ORDER_DELIVERED_SECONDS,
    ORDER_OUT_FOR_DELIVERY_SECONDS,
    ORDER_PREPARING_SECONDS,
    SECOND_CONFIRMATION_THRESHOLD_INR,
    get_settings,
)

IST = ZoneInfo("Asia/Kolkata")

VALID_DIETS = frozenset({"veg", "jain", "eggetarian", "nonveg"})
VALID_VEG_TYPES = frozenset({"veg", "egg", "nonveg"})

_ALLERGEN_ALIASES = {
    "peanuts": "peanut",
    "peanut": "peanut",
    "groundnut": "peanut",
    "groundnuts": "peanut",
    "tree_nut": "tree_nut",
    "tree_nuts": "tree_nut",
    "tree nut": "tree_nut",
    "tree nuts": "tree_nut",
    "treenut": "tree_nut",
    "treenuts": "tree_nut",
    "dairy": "dairy",
    "milk": "dairy",
    "lactose": "dairy",
    "gluten": "gluten",
    "wheat": "gluten",
    "soy": "soy",
    "soya": "soy",
    "egg": "egg",
    "eggs": "egg",
    "shellfish": "shellfish",
    "prawn": "shellfish",
    "prawns": "shellfish",
    "shrimp": "shellfish",
    "crab": "shellfish",
}

_OPEN_HOURS_RE = re.compile(r"^\s*(\d{2}):(\d{2})\s*-\s*(\d{2}):(\d{2})\s*$")
_BUDGET_PATTERNS = (
    re.compile(
        r"(?:under|below|within|max(?:imum)?|up\s*to|less\s*than|at\s*most|budget(?:\s+of|\s*:)?)\s*(?:₹|rs\.?|inr)?\s*(\d{2,6})",
        re.IGNORECASE,
    ),
    re.compile(r"(?:₹|rs\.?|inr)\s*(\d{2,6})\s*(?:max|budget|limit|or\s*less)", re.IGNORECASE),
)
_OVER_BUDGET_ACK_RE = re.compile(
    r"(?:ignore|increase|raise|remove|over|exceed|stretch|bump)\s+(?:my\s+|the\s+)?budget",
    re.IGNORECASE,
)


def extract_request_budget(text: str) -> int | None:
    """Extract an explicit rupee budget from a user message, e.g. 'under 300' -> 300."""
    cleaned = (text or "").replace(",", "")
    for pat in _BUDGET_PATTERNS:
        match = pat.search(cleaned)
        if match:
            val = int(match.group(1))
            if val > 0:
                return val
    return None


def user_allows_over_budget(text: str) -> bool:
    """True only if the user explicitly asks to raise/ignore their budget."""
    return bool(_OVER_BUDGET_ACK_RE.search(text or ""))


class PolicyViolation(ValueError):
    """Raised when a safety or business rule is violated."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def normalize_allergen(name: str) -> str:
    cleaned = name.strip().lower().replace("-", "_")
    return _ALLERGEN_ALIASES.get(cleaned, cleaned.replace(" ", "_"))


def normalize_allergens(allergens: Iterable[str] | None) -> frozenset[str]:
    if not allergens:
        return frozenset()
    return frozenset(normalize_allergen(a) for a in allergens if a and a.strip())


def find_allergen_conflicts(
    dish_allergens: Iterable[str] | None,
    user_allergens: Iterable[str] | None,
) -> list[str]:
    """Return sorted allergen names present in both the dish and user profile."""
    dish_set = normalize_allergens(dish_allergens)
    user_set = normalize_allergens(user_allergens)
    return sorted(dish_set & user_set)


def ensure_no_allergens(
    dish_name: str,
    dish_allergens: Iterable[str] | None,
    user_allergens: Iterable[str] | None,
) -> None:
    """Block any dish containing a user allergen."""
    conflicts = find_allergen_conflicts(dish_allergens, user_allergens)
    if conflicts:
        joined = ", ".join(conflicts)
        raise PolicyViolation(
            code="allergen_conflict",
            message=f"Blocked '{dish_name}': contains allergen(s) {joined}.",
        )


def is_diet_allowed(diet: str | None, veg_type: str, jain_friendly: bool) -> bool:
    """Check whether a dish complies with the user's diet.

    - veg: veg_type == 'veg'
    - jain: veg_type == 'veg' AND jain_friendly == True
    - eggetarian: veg_type in ('veg', 'egg')
    - nonveg: all
    """
    if diet is None:
        return True
    diet_norm = diet.strip().lower()
    if diet_norm not in VALID_DIETS:
        raise PolicyViolation(code="invalid_diet", message=f"Unknown diet: '{diet}'.")
    veg_norm = veg_type.strip().lower()
    if veg_norm not in VALID_VEG_TYPES:
        raise PolicyViolation(code="invalid_veg_type", message=f"Unknown veg_type: '{veg_type}'.")

    if diet_norm == "nonveg":
        return True
    if diet_norm == "eggetarian":
        return veg_norm in {"veg", "egg"}
    if diet_norm == "veg":
        return veg_norm == "veg"
    if diet_norm == "jain":
        return veg_norm == "veg" and bool(jain_friendly)
    return False


def ensure_diet_allowed(
    dish_name: str,
    diet: str | None,
    veg_type: str,
    jain_friendly: bool,
) -> None:
    if not is_diet_allowed(diet, veg_type, jain_friendly):
        raise PolicyViolation(
            code="diet_violation",
            message=(
                f"Blocked '{dish_name}': not compatible with diet '{diet}' "
                f"(veg_type={veg_type}, jain_friendly={bool(jain_friendly)})."
            ),
        )


def parse_open_hours(open_hours: str) -> tuple[time, time]:
    """Parse 'HH:MM-HH:MM' into (start_time, end_time)."""
    match = _OPEN_HOURS_RE.match(open_hours)
    if not match:
        raise ValueError(f"Invalid open_hours format: '{open_hours}'")
    h1, m1, h2, m2 = (int(g) for g in match.groups())
    return time(hour=h1, minute=m1), time(hour=h2, minute=m2)


def is_within_open_hours(open_hours: str, now: datetime | None = None) -> bool:
    """Return True if `now` (converted to IST) falls inside [start, end).

    Handles windows that cross midnight, e.g. '18:00-02:00'.
    """
    start, end = parse_open_hours(open_hours)
    current = (now or datetime.now(timezone.utc)).astimezone(IST).time()

    if start == end:
        return True  # 24-hour window
    if start < end:
        return start <= current < end
    # Crosses midnight (e.g., 18:00-02:00)
    return current >= start or current < end


def can_accept_orders(
    is_open: bool,
    open_hours: str,
    now: datetime | None = None,
    enforce_open_hours: bool | None = None,
) -> tuple[bool, str | None]:
    """Determine if a restaurant can accept orders.

    - `is_open=False` is ALWAYS blocked regardless of ENFORCE_OPEN_HOURS.
    - The IST `open_hours` time window check runs only when ENFORCE_OPEN_HOURS is True
      (default False via config).
    """
    if not is_open:
        return False, "restaurant_closed"

    should_enforce = (
        get_settings().enforce_open_hours
        if enforce_open_hours is None
        else enforce_open_hours
    )
    if should_enforce and not is_within_open_hours(open_hours, now=now):
        return False, "outside_open_hours"

    return True, None


def ensure_restaurant_open(
    restaurant_name: str,
    is_open: bool,
    open_hours: str,
    now: datetime | None = None,
    enforce_open_hours: bool | None = None,
) -> None:
    allowed, reason = can_accept_orders(
        is_open=is_open,
        open_hours=open_hours,
        now=now,
        enforce_open_hours=enforce_open_hours,
    )
    if not allowed:
        if reason == "outside_open_hours":
            raise PolicyViolation(
                code="outside_open_hours",
                message=(
                    f"Blocked '{restaurant_name}': outside open hours "
                    f"({open_hours} IST)."
                ),
            )
        raise PolicyViolation(
            code="restaurant_closed",
            message=f"Blocked '{restaurant_name}': restaurant is currently closed.",
        )


def resolve_budget(
    request_budget: int | None,
    profile_budget: int | None,
) -> int | None:
    """Use the request budget when stated, else fall back to the profile budget."""
    if request_budget is not None:
        return request_budget
    return profile_budget


def ensure_within_budget(
    total_amount: int,
    request_budget: int | None = None,
    profile_budget: int | None = None,
) -> None:
    budget = resolve_budget(request_budget, profile_budget)
    if budget is not None and total_amount > budget:
        raise PolicyViolation(
            code="budget_exceeded",
            message=(
                f"Order total ₹{total_amount} exceeds budget ₹{budget}. "
                "Cannot exceed budget silently."
            ),
        )


def requires_second_confirmation(total_amount: int) -> bool:
    """Orders strictly above ₹2,000 require a second explicit confirmation."""
    return total_amount > SECOND_CONFIRMATION_THRESHOLD_INR


def compute_cart_hash(items: Sequence[tuple[str, int, int]]) -> str:
    """Deterministic SHA-256 hash of sorted (dish_id, quantity, unit_price) tuples."""
    canonical = sorted((str(dish_id), int(qty), int(price)) for dish_id, qty, price in items)
    payload = json.dumps(canonical, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def compute_allergens_hash(allergens: Iterable[str] | None) -> str:
    """Deterministic SHA-256 hash of normalized sorted user allergens."""
    canonical = sorted(normalize_allergens(allergens))
    payload = json.dumps(canonical, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def derive_order_status(
    placed_at: datetime,
    cancelled_at: datetime | None = None,
    now: datetime | None = None,
) -> str:
    """Derive order lifecycle status from timestamps (short demo durations)."""
    if cancelled_at is not None:
        return "CANCELLED"

    placed_utc = placed_at if placed_at.tzinfo else placed_at.replace(tzinfo=timezone.utc)
    current_utc = (now or datetime.now(timezone.utc))
    if current_utc.tzinfo is None:
        current_utc = current_utc.replace(tzinfo=timezone.utc)

    elapsed = (current_utc - placed_utc).total_seconds()
    if elapsed < ORDER_ACCEPTED_SECONDS:
        return "PLACED"
    if elapsed < ORDER_PREPARING_SECONDS:
        return "ACCEPTED"
    if elapsed < ORDER_OUT_FOR_DELIVERY_SECONDS:
        return "PREPARING"
    if elapsed < ORDER_DELIVERED_SECONDS:
        return "OUT_FOR_DELIVERY"
    return "DELIVERED"


# --- Safe model-facing serializers (explicit allowlist, NEVER expose description) ---


def serialize_restaurant_safe(
    restaurant: Any,
    *,
    eta_minutes: int | None = None,
    accepting_orders: bool | None = None,
    closed_reason: str | None = None,
) -> dict[str, Any]:
    """Serialize a Restaurant WITHOUT its untrusted `description` field."""
    payload: dict[str, Any] = {
        "id": restaurant.id,
        "name": restaurant.name,
        "city": restaurant.city,
        "cuisine": restaurant.cuisine,
        "rating": float(restaurant.rating),
        "open_hours": restaurant.open_hours,
        "is_open": bool(restaurant.is_open),
        "price_band": int(restaurant.price_band),
    }
    if eta_minutes is not None:
        payload["eta_minutes"] = int(eta_minutes)
    if accepting_orders is not None:
        payload["accepting_orders"] = bool(accepting_orders)
    if closed_reason is not None:
        payload["closed_reason"] = closed_reason
    return payload


def serialize_dish_safe(
    dish: Any,
    *,
    cuisine: str,
    restaurant_name: str | None = None,
    eta_minutes: int | None = None,
) -> dict[str, Any]:
    """Serialize a Dish with parsed variant and inferred categories."""
    base_name = getattr(dish, "base_name", None)
    variant = getattr(dish, "variant", None)
    if base_name is None:
        base_name, variant = parse_variant(dish.name)

    payload: dict[str, Any] = {
        "id": dish.id,
        "restaurant_id": dish.restaurant_id,
        "name": dish.name,
        "base_name": base_name,
        "variant": variant,
        "veg_type": dish.veg_type,
        "jain_friendly": bool(dish.jain_friendly),
        "spice_level": int(dish.spice_level),
        "allergens": list(dish.allergens or []),
        "price": int(dish.price),
        "prep_minutes": int(dish.prep_minutes),
        "rating": float(dish.rating),
        "categories": sorted(infer_categories(dish.name, cuisine)),
    }
    if restaurant_name is not None:
        payload["restaurant_name"] = restaurant_name
    if eta_minutes is not None:
        payload["eta_minutes"] = int(eta_minutes)
    return payload
