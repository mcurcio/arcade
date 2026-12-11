"""The nightly converge window as a drop-in for arcade-agent.timer (docs/agent.md#the-timer)."""

from __future__ import annotations

import re

WINDOW = re.compile(r"^([01][0-9]|2[0-3]):([0-5][0-9])-([01][0-9]|2[0-3]):([0-5][0-9])$")
FALLBACK_WINDOW = "03:00-05:00"


def window_seconds(window: str) -> tuple[str, int]:
    """("HH:MM", length in seconds); a window that ends before it starts wraps past midnight, and a
    window whose ends are equal is a whole day."""
    m = WINDOW.match(window)
    if not m:
        raise ValueError(f"not a HH:MM-HH:MM window: {window!r}")
    start = int(m.group(1)) * 60 + int(m.group(2))
    end = int(m.group(3)) * 60 + int(m.group(4))
    length = (end - start) % (24 * 60) or 24 * 60
    return f"{m.group(1)}:{m.group(2)}", length * 60


def dropin_text(window: str) -> str:
    start, length = window_seconds(window)
    # The empty OnCalendar= clears the packaged schedule before this one replaces it.
    # FixedRandomDelay keeps one random point in the window per cabinet instead of a new one nightly.
    return (
        f"# Written by arcade-agent from the profile's updates.window ({window}).\n"
        "[Timer]\n"
        "OnCalendar=\n"
        f"OnCalendar=*-*-* {start}:00\n"
        f"RandomizedDelaySec={max(length - 60, 0)}\n"
        "FixedRandomDelay=true\n"
    )
