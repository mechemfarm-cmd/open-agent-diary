"""Read-only access to the reasoning Hermes records alongside its messages.

Hermes stores the model's reasoning for each assistant message in its own message
store (``state.db``), independently of the ``show_reasoning`` display setting —
that setting only controls whether reasoning is *streamed to the chat*, not
whether it is captured. This module reads it back for display.

Three rules govern everything here:

1. **The connection is read-only, enforced by SQLite itself.** The database is
   opened with the ``mode=ro`` URI parameter rather than by convention or by
   remembering not to write. A stray ``INSERT`` raises rather than corrupting a
   store this process does not own.

2. **The path is server configuration, never request input.** Read-only stops
   writes; it does not stop *disclosure*. A caller who can name an arbitrary path
   can ask this service to open any readable SQLite file on the host and hand back
   its contents, which would turn a reasoning viewer into a general database
   reader. The path therefore comes from the environment
   (:func:`resolve_state_db`), and no route accepts one.

3. **This is the only module that knows the Hermes schema.** Everything above it
   works in :class:`ReasoningStep` and :class:`SessionSummary` terms. The shape is
   validated once, at open, and an unsupported store is reported as
   :class:`ReasoningStoreError` naming what is missing — not as a generic 500 from
   somewhere deeper.

Reasoning is not present for every message. Roughly two in five carry it. A step
with no reasoning is reported as ``None`` so callers can render an explicit gap —
an empty box would read as "it thought nothing", which is a different claim.
"""

from __future__ import annotations

import json
import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

__all__ = [
    "ReasoningStep",
    "SessionSummary",
    "StepsResult",
    "ReasoningStoreError",
    "STATE_DB_ENV",
    "HERMES_HOME_ENV",
    "hermes_home",
    "resolve_state_db",
    "list_sessions",
    "read_steps",
]

STATE_DB_ENV = "AGENT_DIARY_HERMES_STATE_DB"
HERMES_HOME_ENV = "HERMES_HOME"

# The columns this feature reads. Validated once per connection, so a renamed or
# removed column is reported as an unsupported schema rather than surfacing from
# whichever query happened to touch it first.
_REQUIRED_MESSAGE_COLUMNS = frozenset(
    {
        "id",
        "session_id",
        "role",
        "content",
        "tool_call_id",
        "tool_calls",
        "tool_name",
        "timestamp",
        "reasoning",
        "reasoning_content",
    }
)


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


@dataclass(frozen=True)
class StepsResult:
    """Steps, plus what the read actually covered.

    ``limit`` bounds *messages read*, not steps returned — a session is mostly
    user and tool rows, so asking for 500 messages can legitimately yield far
    fewer turns. Without this metadata a caller cannot tell a truncated read from
    a turn whose tool result genuinely fell outside the window, and those mean
    very different things to someone reading the page.
    """

    steps: list[ReasoningStep]
    messages_read: int
    truncated: bool

    @property
    def steps_returned(self) -> int:
        return len(self.steps)


def hermes_home() -> Path:
    """The configured Hermes home: ``HERMES_HOME`` if set, else ``~/.hermes``."""
    raw = os.environ.get(HERMES_HOME_ENV)
    if raw:
        return Path(raw).expanduser()
    return Path.home() / ".hermes"


def resolve_state_db(explicit: str | Path | None = None) -> Path:
    """Resolve the message store from server configuration.

    Precedence: ``explicit`` (used by tests), then ``AGENT_DIARY_HERMES_STATE_DB``,
    then ``$HERMES_HOME/state.db``.

    Never called with anything derived from a request. Symlinks are refused: a
    symlink inside an allowed directory can point anywhere, so resolving first and
    checking the target afterwards would be checking the wrong path.
    """
    if explicit is not None:
        candidate = Path(explicit).expanduser()
    elif os.environ.get(STATE_DB_ENV):
        candidate = Path(os.environ[STATE_DB_ENV]).expanduser()
    else:
        candidate = hermes_home() / "state.db"

    if candidate.is_symlink():
        raise ReasoningStoreError(
            f"refusing to open a symlinked reasoning store: {candidate}"
        )
    if not candidate.exists():
        raise ReasoningStoreError(f"reasoning store not found: {candidate}")
    if not candidate.is_file():
        raise ReasoningStoreError(f"reasoning store is not a regular file: {candidate}")
    return candidate


def _connect_ro(db_path: Path) -> sqlite3.Connection:
    """Open the store read-only, and check its shape before use.

    ``mode=ro`` is the enforcement, not a hint: writes raise ``OperationalError``
    at the SQLite layer. A malformed store raises :class:`ReasoningStoreError`
    here rather than failing later inside a query.
    """
    path = Path(db_path)
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
    except sqlite3.Error as exc:
        raise ReasoningStoreError(f"could not open reasoning store {path}: {exc}") from exc
    conn.row_factory = sqlite3.Row
    try:
        _validate_schema(conn)
    except ReasoningStoreError:
        conn.close()
        raise
    except sqlite3.Error as exc:
        conn.close()
        raise ReasoningStoreError(f"could not read reasoning store {path}: {exc}") from exc
    return conn


def _validate_schema(conn: sqlite3.Connection) -> None:
    """Fail once, clearly, if this is not a store we understand."""
    try:
        rows = conn.execute("PRAGMA table_info(messages)").fetchall()
    except sqlite3.Error as exc:
        raise ReasoningStoreError(f"not a readable Hermes message store: {exc}") from exc
    if not rows:
        raise ReasoningStoreError(
            "unsupported Hermes message store: no `messages` table. This feature "
            "reads Hermes' own message store and cannot read another database."
        )
    present = {r["name"] for r in rows}
    missing = sorted(_REQUIRED_MESSAGE_COLUMNS - present)
    if missing:
        raise ReasoningStoreError(
            "unsupported Hermes message store schema: missing column(s) "
            + ", ".join(missing)
        )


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
    pretend the rest are absent.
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


def _resolve(db_path: Path | str | None) -> Path:
    return Path(db_path) if db_path is not None else resolve_state_db()


def list_sessions(db_path: Path | str | None = None, *, limit: int = 100) -> list[SessionSummary]:
    """Sessions that have reasoning, most recent first.

    Sessions with no reasoning at all are omitted: a picker full of sessions that
    open onto nothing is worse than a shorter list.

    ``db_path`` exists for tests. No route passes it — see the module docstring.
    """
    with _connect_ro(_resolve(db_path)) as conn:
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
    db_path: Path | str | None = None,
    *,
    session_id: str | None = None,
    limit: int = 500,
) -> StepsResult:
    """Assistant turns in order, each paired with the result of what it did.

    Results are matched to the preceding assistant message by ``tool_call_id``, so
    a step shows what actually came back rather than the next tool message that
    happened to appear.

    ``limit`` bounds messages read. The result reports how many messages were read
    and whether the window was exhausted, so a caller can tell truncation from a
    genuinely absent result.
    """
    if session_id is None:
        sessions = list_sessions(db_path, limit=1)
        if not sessions:
            return StepsResult(steps=[], messages_read=0, truncated=False)
        session_id = sessions[0].session_id

    with _connect_ro(_resolve(db_path)) as conn:
        # One row beyond the limit tells us whether the window was exhausted,
        # without a second query.
        rows = conn.execute(
            """
            SELECT id, role, content, tool_call_id, tool_calls, tool_name,
                   timestamp, reasoning, reasoning_content
              FROM messages
             WHERE session_id = ?
             ORDER BY timestamp ASC, id ASC
             LIMIT ?
            """,
            (session_id, int(limit) + 1),
        ).fetchall()

    truncated = len(rows) > int(limit)
    rows = rows[: int(limit)]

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

    return StepsResult(steps=steps, messages_read=len(rows), truncated=truncated)
