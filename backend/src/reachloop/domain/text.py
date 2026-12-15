"""Text from outside the system, made safe to store.

PostgreSQL cannot hold a NUL character in a text or JSON column, so one in a WhatsApp message,
a call result, an uploaded file or a model's answer would fail the write that carries it, and
lose the message or the result with it.
"""

from __future__ import annotations

from typing import Any


def strip_nul(value: Any) -> Any:
    """`value` with NUL characters removed from every string in it."""
    if isinstance(value, str):
        return value.replace("\x00", "")
    if isinstance(value, dict):
        return {strip_nul(k): strip_nul(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return type(value)(strip_nul(v) for v in value)
    return value
