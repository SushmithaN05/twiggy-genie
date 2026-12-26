from app.genie import _PREVIEW_REQUEST, _preview_reply, _split_numbered_list


def test_preview_requests_are_recognised():
    for text in ("preview my order", "Preview", "checkout", "please preview the cart"):
        assert _PREVIEW_REQUEST.match(text), text
    for text in ("add two dosas and preview", "preview the menu", "yes"):
        assert not _PREVIEW_REQUEST.match(text), text


def test_preview_reply_uses_real_cart():
    reply = _preview_reply(
        {"restaurant": {"name": "Sweet Corner 85"}, "items": [{"name": "Dosa", "quantity": 1}], "total_amount": 272},
        False,
    )
    assert "1× Dosa" in reply and "₹272" in reply and "**yes**" in reply


def test_run_together_list_is_split() -> None:
    text = "1. **Dosa** - ₹272 2. **Paneer** - ₹184"
    assert _split_numbered_list(text) == "1. **Dosa** - ₹272\n2. **Paneer** - ₹184"
