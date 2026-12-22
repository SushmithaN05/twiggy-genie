"""Dish variant parsing and category inference (no category exists in dataset)."""

from __future__ import annotations

import re

_VARIANT_RE = re.compile(r"^(?P<base>.+?)\s*\((?P<variant>[^)]+)\)\s*$")

DESSERT_BASE_NAMES = frozenset(
    {
        "chocolate brownie",
        "fruit custard",
        "gulab jamun",
        "peanut chikki",
        "rasmalai",
    }
)

LIGHT_BASE_NAMES = frozenset(
    {
        "bhel puri",
        "dabeli",
        "fruit custard",
        "grilled chicken bowl",
        "idli sambar",
        "lemon rice",
        "medu vada",
        "millet khichdi",
        "paneer tikka salad",
        "pani puri",
        "quinoa salad",
        "rava upma",
        "sprouts chaat",
    }
)

LUNCH_DINNER_BASE_NAMES = frozenset(
    {
        "aloo paratha",
        "butter chicken",
        "chettinad chicken",
        "chicken kathi roll",
        "chilli paneer",
        "chole bhature",
        "crab masala",
        "dal makhani",
        "egg biryani",
        "egg fried rice",
        "fish fry",
        "grilled chicken bowl",
        "hyderabadi chicken biryani",
        "idli sambar",
        "jeera rice",
        "kadai paneer",
        "kung pao chicken",
        "lemon rice",
        "masala dosa",
        "millet khichdi",
        "mutton biryani",
        "mysore masala dosa",
        "paneer biryani",
        "paneer butter masala",
        "paneer tikka salad",
        "pav bhaji",
        "prawn curry",
        "quinoa salad",
        "rava upma",
        "rogan josh",
        "schezwan fried rice",
        "vada pav",
        "veg dum biryani",
        "veg hakka noodles",
        "veg manchurian",
        "veg thali",
    }
)

SNACK_BASE_NAMES = frozenset(
    {
        "bhel puri",
        "chicken kathi roll",
        "dabeli",
        "medu vada",
        "pani puri",
        "pav bhaji",
        "peanut chikki",
        "sprouts chaat",
        "vada pav",
    }
)

CATEGORY_ALIASES = {
    "dessert": "dessert",
    "desserts": "dessert",
    "sweet": "dessert",
    "sweets": "dessert",
    "light": "light",
    "healthy": "light",
    "salad": "light",
    "lunch": "lunch",
    "dinner": "dinner",
    "meal": "lunch",
    "snack": "snack",
    "snacks": "snack",
}


def parse_variant(name: str) -> tuple[str, str | None]:
    """Split 'Masala Dosa (Large)' into ('Masala Dosa', 'Large')."""
    cleaned = name.strip()
    match = _VARIANT_RE.match(cleaned)
    if not match:
        return cleaned, None
    return match.group("base").strip(), match.group("variant").strip()


def infer_categories(dish_name: str, cuisine: str) -> frozenset[str]:
    """Infer meal categories from dish base name and restaurant cuisine."""
    base_name, variant = parse_variant(dish_name)
    base_lower = base_name.lower()
    variant_lower = (variant or "").lower()
    cuisine_lower = cuisine.strip().lower()

    categories: set[str] = set()

    if base_lower in DESSERT_BASE_NAMES or cuisine_lower == "desserts":
        categories.add("dessert")

    if base_lower in LIGHT_BASE_NAMES or cuisine_lower == "healthy":
        # A Combo or Large variant is not considered a light portion.
        if variant_lower not in {"combo", "large"}:
            categories.add("light")

    if base_lower in LUNCH_DINNER_BASE_NAMES:
        categories.add("lunch")
        categories.add("dinner")

    if base_lower in SNACK_BASE_NAMES:
        categories.add("snack")

    # Fallback: ensure every dish belongs to at least one broad category.
    if not categories:
        categories.add("lunch")
        categories.add("dinner")

    return frozenset(categories)


def normalize_category(category: str) -> str:
    cleaned = category.strip().lower()
    return CATEGORY_ALIASES.get(cleaned, cleaned)


def matches_category(dish_name: str, cuisine: str, category: str) -> bool:
    target = normalize_category(category)
    return target in infer_categories(dish_name, cuisine)
