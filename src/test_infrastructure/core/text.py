from __future__ import annotations

MAX_FAILURE_CHARS: int = 8000
"""Cap for one captured blob (stdout, stderr, diff, JUnit failure) in a result."""


def truncate_middle(text: str, limit: int = MAX_FAILURE_CHARS) -> str:
    """Bound `text` to about `limit` characters, cutting from the middle.

    The head keeps the context and the (larger) tail keeps the end of the output,
    where panics and assertion messages usually are. The cut is marked.
    """
    if len(text) <= limit:
        return text
    head = limit // 4
    tail = limit - head
    cut = len(text) - head - tail
    return f"{text[:head]}\n... [truncated {cut} chars] ...\n{text[-tail:]}"


MAX_ERROR_ENTRIES: int = 20
"""Cap for the number of compiler diagnostics kept in a result."""


def cap_messages(
    items: list[str],
    max_items: int = MAX_ERROR_ENTRIES,
    limit: int = MAX_FAILURE_CHARS,
) -> list[str]:
    """Bound a list of diagnostics in count and in the size of each entry.

    The first `max_items` are kept (later ones usually cascade from them) and the
    rest are summarised by one trailing `... and N more` entry.
    """
    kept = [truncate_middle(item, limit) for item in items[:max_items]]
    if len(items) > max_items:
        kept.append(f"... and {len(items) - max_items} more")
    return kept
