from app.search import search_restaurants
from tests.test_dataset_and_search import db_session  # noqa: F401


def _run(db_session, **kw):
    return search_restaurants(db_session, city="Bengaluru", diet="veg", allergens=["peanut"],
                              max_price=300, max_eta_minutes=30, **kw)["results"]


def test_spicy_word_becomes_a_spice_filter(db_session):  # noqa: F811
    for kw in ({"query": "spicy"}, {"query": "spicy food"}, {"category": "spicy"}):
        rows = _run(db_session, **kw)
        assert rows, kw
        for dish in (d for r in rows for d in r["sample_dishes"]):
            assert dish["spice_level"] >= 3 and dish["price"] <= 300
            assert "peanut" not in dish["allergens"] and dish["veg_type"] == "veg"
