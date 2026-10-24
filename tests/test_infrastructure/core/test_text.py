from __future__ import annotations

from test_infrastructure.core.text import (
    MAX_FAILURE_CHARS,
    cap_messages,
    truncate_middle,
)


def test_short_text_is_unchanged() -> None:
    assert truncate_middle("abc", 10) == "abc"
    assert truncate_middle("x" * 10, 10) == "x" * 10


def test_long_text_keeps_head_and_tail_and_marks_the_cut() -> None:
    text = "HEAD" + "x" * 100_000 + "TAIL"
    out = truncate_middle(text, 1000)
    assert out.startswith("HEAD")
    assert out.endswith("TAIL")
    assert "[truncated 99" in out
    assert len(out) <= 1000 + 60


def test_tail_gets_the_larger_share() -> None:
    text = "a" * 5000 + "b" * 5000
    out = truncate_middle(text, 1000)
    assert out.count("b") > out.count("a")


def test_default_limit_is_applied_by_constant() -> None:
    out = truncate_middle("z" * (MAX_FAILURE_CHARS * 10), MAX_FAILURE_CHARS)
    assert len(out) < MAX_FAILURE_CHARS + 60


def test_cap_messages_keeps_a_short_list() -> None:
    assert cap_messages(["a", "b"], max_items=5) == ["a", "b"]


def test_cap_messages_keeps_the_first_n_and_counts_the_rest() -> None:
    out = cap_messages([f"e{i}" for i in range(100)], max_items=3)
    assert out[:3] == ["e0", "e1", "e2"]
    assert out[3] == "... and 97 more"
    assert len(out) == 4


def test_cap_messages_truncates_each_entry() -> None:
    out = cap_messages(["x" * 1_000_000], max_items=3, limit=1000)
    assert len(out) == 1
    assert len(out[0]) < 1100
    assert "[truncated" in out[0]
