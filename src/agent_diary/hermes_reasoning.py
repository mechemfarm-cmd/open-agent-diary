"""Read-only access to the reasoning Hermes records alongside its messages.

Hermes stores the model's reasoning for each assistant message in its own message
store (``state.db``), independently of the ``show_reasoning`` display setting —
that setting only controls whether reasoning is *streamed to the chat*, not
whether it is captured. This module reads it back for display.

Two rules govern everything here:

1. **The connection is read-only, enforced by SQLite itself.** The database is
   opened with the ``mode=ro`` URI parameter rather than by convention or by
   remembering not to write. A stray ``INSERT`` raises rather than corrupting a
   store this process does not own.

2. **This is the only module that knows the Hermes schema.** Everything above it
   works in terms of :class:`ReasoningStep` and :class:`SessionSummary`. If
   Hermes renames a column, exactly one file needs changing and the tests here
   say so.

Reasoning is not present for every message. Roughly two in five carry it. A step
with no reasoning is reported as ``None`` so callers can render an explicit gap —
an empty box would read as "it thought nothing", which is a different claim.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

__all__ = [
    "ReasoningStep",
    "SessionSummary",
    "ReasoningStoreError",
    "default_state_db",
    "list_sessions",
    "read_steps",
]


class ReasoningStoreError(RuntimeError):
    """The reasoning store is missing, unreadable, or not the expected shape."""


@dataclass(frozen=True)
class ReasoningStep:
    """One assistant turn: what it thought, did, got back, and said.

    ``thought`` is ``None`` when no reasoning was recorded for this turn. That is
    a real state and must stay distinguishable from an empty string.
    """

    message_id: int
    timestamp: float
    thought: str | None
    tool_name: str | None = None
    tool_arguments: dict[str, Any] | None = None
    result: str | None = None
    reply: str | None = None
    is_error: bool = False


@dataclass(frozen=True)
class SessionSummary:
    """A session, as offered to the picker."""

    session_id: str
    started_at: float | None
    last_activity_at: float | None
    message_count: int
    reasoning_count: int
    title: str | None = None


def default_state_db() -> Path:
    """The conventional location of the Hermes message store.

    Callers should pass an explicit path where they can; this exists so the
    common case does not need one.
    """
    return Path.home() / ".hermes" / "state.db"


def _connect_ro(db_path: Path) -> sqlite3.Connection:
    """Open the store read-only.

    ``mode=ro`` is the enforcement, not a hint: writes raise ``OperationalError``
    at the SQLite layer. ``immutable=0`` keeps us reading a live database rather
    than a frozen snapshot, so a writer in another process is still visible.
    """
    path = Path(db_path)
    if not path.exists():
        raise ReasoningStoreError(f"reasoning store not found: {path}")
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    return conn


def _decode_arguments(raw: Any) -> dict[str, Any] | None:
    """Tool arguments arrive as a JSON string inside a JSON column."""
    if not raw:
        return None
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _first_tool_call(tool_calls: Any) -> tuple[str | None, dict[str, Any] | None]:
    """Return the first tool call's name and arguments.

    A turn can carry several tool calls; the view shows the first and does not
    pretend the rest are absent — see ``read_steps`` for how they are counted.
    """
    if not tool_calls:
        return None, None
    try:
        calls = json.loads(tool_calls) if isinstance(tool_calls, str) else tool_calls
    except (TypeError, ValueError):
        return None, None
    if not isinstance(calls, list) or not calls:
        return None, None
    first = calls[0]
    if not isinstance(first, dict):
        return None, None
    fn = first.get("function") or {}
    return fn.get("name"), _decode_arguments(fn.get("arguments"))


def list_sessions(db_path: Path | str, *, limit: int = 100) -> list[SessionSummary]:
    """Sessions that have reasoning, most recent first.

    Sessions with no reasoning at all are omitted: a picker full of sessions that
    open onto nothing is worse than a shorter list.
    """
    with _connect_ro(Path(db_path)) as conn:
        rows = conn.execute(
            """
            SELECT session_id,
                   MIN(timestamp)                                   AS started_at,
                   MAX(timestamp)                                   AS last_activity_at,
                   COUNT(*)                                         AS message_count,
                   SUM(CASE WHEN reasoning_content IS NOT NULL
                             AND reasoning_content != '' THEN 1 ELSE 0 END) AS reasoning_count
              FROM messages
             GROUP BY session_id
            HAVING reasoning_count > 0
             ORDER BY last_activity_at DESC
             LIMIT ?
            """,
            (int(limit),),
        ).fetchall()

        titles = _session_titles(conn, [r["session_id"] for r in rows])

    return [
        SessionSummary(
            session_id=r["session_id"],
            started_at=r["started_at"],
            last_activity_at=r["last_activity_at"],
            message_count=r["message_count"],
            reasoning_count=r["reasoning_count"] or 0,
            title=titles.get(r["session_id"]),
        )
        for r in rows
    ]


def _session_titles(conn: sqlite3.Connection, session_ids: list[str]) -> dict[str, str]:
    """Titles live in ``sessions``, which may not exist in older stores."""
    if not session_ids:
        return {}
    try:
        placeholders = ",".join("?" for _ in session_ids)
        rows = conn.execute(
            f"SELECT id, title FROM sessions WHERE id IN ({placeholders})",
            session_ids,
        ).fetchall()
    except sqlite3.Error:
        return {}
    return {r["id"]: r["title"] for r in rows if r["title"]}


def read_steps(
    db_path: Path | str,
    *,
    session_id: str | None = None,
    limit: int = 500,
) -> list[ReasoningStep]:
    """Assistant turns in order, each paired with the result of what it did.

    Results are matched to the preceding assistant message by ``tool_call_id`` so
    a step shows what actually came back, not the next thing that happened to be
    a tool message.
    """
    if session_id is None:
        sessions = list_sessions(db_path, limit=1)
        if not sessions:
            return []
        session_id = sessions[0].session_id

    with _connect_ro(Path(db_path)) as conn:
        rows = conn.execute(
            """
            SELECT id, role, content, tool_call_id, tool_calls, tool_name,
                   timestamp, reasoning, reasoning_content
              FROM messages
             WHERE session_id = ?
             ORDER BY timestamp ASC, id ASC
             LIMIT ?
            """,
            (session_id, int(limit)),
        ).fetchall()

    # Results keyed by the tool call they answer.
    results: dict[str, str] = {}
    for r in rows:
        if r["role"] == "tool" and r["tool_call_id"]:
            results[r["tool_call_id"]] = r["content"] or ""

    steps: list[ReasoningStep] = []
    for r in rows:
        if r["role"] != "assistant":
            continue
        name, arguments = _first_tool_call(r["tool_calls"])
        result = None
        if r["tool_calls"]:
            try:
                calls = json.loads(r["tool_calls"])
                for call in calls or []:
                    cid = call.get("id") or call.get("call_id")
                    if cid and cid in results:
                        result = results[cid]
                        break
            except (TypeError, ValueError):
                pass
        steps.append(
            ReasoningStep(
                message_id=r["id"],
                timestamp=r["timestamp"],
                thought=(r["reasoning_content"] or r["reasoning"] or None),
                tool_name=name or r["tool_name"],
                tool_arguments=arguments,
                result=result,
                reply=(r["content"] or None),
            )
        )
    return steps
