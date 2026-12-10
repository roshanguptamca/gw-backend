from catalogue import Record, list_published


def test_filter_and_fallback():
    records = (
        Record("2", "draft", "stories", {"en": "Draft"}, 300, False),
        Record("1", "golu", "stories", {"en": "Golu", "hi": "गोलू"}, 300, True),
        Record("3", "math", "maths", {"en": "Math"}, 60, True),
    )
    assert [r["id"] for r in list_published(records, "hi", None, 50, 0)] == ["1", "3"]
    assert list_published(records, "hi", "stories", 50, 0)[0]["title"] == "गोलू"
    assert list_published(records, "nl", "stories", 50, 0)[0]["locale"] == "en"
    assert list_published(records, "en", None, 1, 1)[0]["id"] == "3"
