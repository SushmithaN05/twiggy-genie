from app.genie import _build_gemini_contents


def test_last_reply_carries_dish_ids_for_the_first_one():
    call = {"name": "search_restaurants", "is_error": False, "result": {"results": [
        {"name": "Sweet Corner 85", "sample_dishes": [{"id": "D0001", "name": "Dosa", "price": 272}]}]}}
    history = [
        {"role": "user", "content": "spicy"},
        {"role": "assistant", "content": "1. Dosa " + "x" * 600, "tool_calls": [call]},
    ]
    contents = _build_gemini_contents(history, "add the first one")
    previous = contents[-2]["parts"][0]["text"]
    assert "D0001 | Dosa | Sweet Corner 85 | 272" in previous
    assert "x" * 600 in previous
