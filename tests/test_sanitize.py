from textbook_creator.sanitize import sanitize_markdown


def test_strips_emoji():
    out = sanitize_markdown("Great work 🎉👍 done ✅")
    assert "🎉" not in out and "👍" not in out and "✅" not in out
    assert "Great work" in out and "done" in out


def test_flattens_details_summary():
    src = "<details><summary>Hint</summary>The answer is 42.</details>"
    out = sanitize_markdown(src)
    assert "<details>" not in out and "<summary>" not in out
    assert "**Hint**" in out
    assert "The answer is 42." in out


def test_collapses_fill_in_the_blank_runs():
    out = sanitize_markdown("Name: ____________________ and date: ....................")
    assert "_" * 21 not in out
    assert "." * 21 not in out
    assert "__________" in out  # collapsed to 10


def test_collapses_escaped_blanks():
    out = sanitize_markdown(r"Answer: \_\_\_\_\_\_\_\_\_\_\_\_")
    assert r"\_\_\_\_\_\_\_\_\_\_" in out
    assert r"\_" * 12 not in out


def test_trims_trailing_whitespace():
    assert sanitize_markdown("line with spaces   \nnext") == "line with spaces\nnext"


def test_leaves_normal_markdown_untouched():
    src = "# Heading\n\nSome **bold** and a list:\n\n- a\n- b\n"
    assert sanitize_markdown(src) == src
