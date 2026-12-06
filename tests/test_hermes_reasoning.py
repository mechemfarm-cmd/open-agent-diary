"""Tests for the read-only Hermes reasoning adapter.

The fixture builds a miniature version of the real message store using only the
columns the adapter reads. That is deliberate: if the adapter starts depending on
a column the fixture does not have, these tests fail, which is the alarm we want.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from agent_diary.hermes_reasoning import (
    ReasoningStoreError,
    list_sessions,
    read_steps,
)


def _make_store(path: Path) -> None:
    """Two sessions. The newer one has reasoning, a tool call, and a plain turn."""
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE messages (
            id                INTEGER PRIMARY KEY,
            session_id        TEXT NOT NULL,
            role              TEXT NOT NULL,
            content           TEXT,
            tool_call_id      TEXT,
            tool_calls        TEXT,
            tool_name         TEXT,
            timestamp         REAL NOT NULL,
            reasoning         TEXT,
            reasoning_content TEXT
        );
        CREATE TABLE sessions (id TEXT PRIMARY KEY, title TEXT);
        """
    )
    conn.executemany(
        "INSERT INTO messages (id, session_id, role, content, tool_call_id, tool_calls,"
        " tool_name, timestamp, reasoning, reasoning_content)"
        " VALUES (?,?,?,?,?,?,?,?,?,?)",
        [
            # ── older session: reasoning only, no tools ──
            (1, "old", "user", "hello", None, None, None, 100.0, None, None),
            (2, "old", "assistant", None, None, None, None, 101.0, None, "thinking about it"),
            # ── newer session: a tool step, then a plain reply ──
            (3, "new", "user", "check the disk", None, None, None, 200.0, None, None),
            (
                4, "new", "assistant", None, None,
                '[{"id": "call_1", "function": {"name": "terminal",'
                ' "arguments": "{\\"command\\": \\"df -h\\"}"}}]',
                None, 201.0, None, "I should check the disk first",
            ),
            (5, "new", "tool", "/dev/sda1  40G used", "call_1", None, "terminal", 202.0, None, None),
            # a turn with no reasoning at all — the gap must survive
            (6, "new", "assistant", "The disk is nearly full.", None, None, None, 203.0, None, None),
        ],
    )
    conn.execute("INSERT INTO sessions (id, title) VALUES ('new', 'Disk check')")
    conn.commit()
    conn.close()


@pytest.fixture()
def store(tmp_path: Path) -> Path:
    db = tmp_path / "state.db"
    _make_store(db)
    return db


# ── the read-only guarantee ────────────────────────────────────────────────

def test_the_connection_cannot_write(store: Path) -> None:
    """Read-only is enforced by SQLite, not by our good intentions."""
    from agent_diary.hermes_reasoning import _connect_ro

    with _connect_ro(store) as conn:
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("DELETE FROM messages")


def test_a_missing_store_is_a_clear_error(tmp_path: Path) -> None:
    with pytest.raises(ReasoningStoreError):
        read_steps(tmp_path / "nope.db")


# ── reading steps ──────────────────────────────────────────────────────────

def test_a_tool_step_carries_thought_action_and_result(store: Path) -> None:
    steps = read_steps(store, session_id="new")
    tool_step = steps[0]
    assert tool_step.thought == "I should check the disk first"
    assert tool_step.tool_name == "terminal"
    assert tool_step.tool_arguments == {"command": "df -h"}
    assert tool_step.result == "/dev/sda1  40G used"


def test_the_visible_reply_is_captured_separately(store: Path) -> None:
    steps = read_steps(store, session_id="new")
    reply_step = steps[1]
    assert reply_step.reply == "The disk is nearly full."
    assert reply_step.tool_name is None


def test_a_step_without_reasoning_is_a_gap_not_an_empty_string(store: Path) -> None:
    """None and '' mean different things and must not be conflated."""
    steps = read_steps(store, session_id="new")
    assert steps[1].thought is None
    assert steps[1].thought != ""


def test_steps_are_in_chronological_order(store: Path) -> None:
    steps = read_steps(store, session_id="new")
    assert [s.message_id for s in steps] == [4, 6]


def test_reasoning_falls_back_to_the_legacy_column(tmp_path: Path) -> None:
    """Older rows populate `reasoning` rather than `reasoning_content`."""
    db = tmp_path / "state.db"
    _make_store(db)
    conn = sqlite3.connect(db)
    conn.execute(
        "INSERT INTO messages (id, session_id, role, timestamp, reasoning)"
        " VALUES (7, 'old', 'assistant', 102.0, 'from the old column')"
    )
    conn.commit()
    conn.close()

    steps = read_steps(db, session_id="old")
    assert steps[-1].thought == "from the old column"


def test_no_session_id_reads_the_most_recent(store: Path) -> None:
    steps = read_steps(store)
    assert steps, "expected the most recent session to be read"
    assert steps[0].message_id in {4, 6}


# ── listing sessions ───────────────────────────────────────────────────────

def test_sessions_are_newest_first(store: Path) -> None:
    sessions = list_sessions(store)
    assert [s.session_id for s in sessions] == ["new", "old"]


def test_sessions_report_their_reasoning_counts(store: Path) -> None:
    by_id = {s.session_id: s for s in list_sessions(store)}
    assert by_id["new"].reasoning_count == 1
    assert by_id["new"].message_count == 4
    assert by_id["new"].title == "Disk check"


def test_sessions_without_reasoning_are_omitted(tmp_path: Path) -> None:
    db = tmp_path / "state.db"
    _make_store(db)
    conn = sqlite3.connect(db)
    conn.execute(
        "INSERT INTO messages (id, session_id, role, content, timestamp)"
        " VALUES (8, 'silent', 'user', 'nothing here', 300.0)"
    )
    conn.execute(
        "INSERT INTO messages (id, session_id, role, content, timestamp)"
        " VALUES (9, 'silent', 'assistant', 'no reasoning either', 301.0)"
    )
    conn.commit()
    conn.close()

    ids = [s.session_id for s in list_sessions(db)]
    assert "silent" not in ids


def test_titles_are_optional(tmp_path: Path) -> None:
    """A store without a `sessions` table still lists sessions."""
    db = tmp_path / "state.db"
    _make_store(db)
    conn = sqlite3.connect(db)
    conn.execute("DROP TABLE sessions")
    conn.commit()
    conn.close()

    sessions = list_sessions(db)
    assert sessions
    assert all(s.title is None for s in sessions)
