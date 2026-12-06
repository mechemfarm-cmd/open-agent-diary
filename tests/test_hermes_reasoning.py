"""Tests for the read-only Hermes reasoning adapter.

The fixture builds a miniature version of the real message store using only the
columns the adapter reads. That is deliberate: if the adapter starts depending on
a column the fixture does not have, these tests fail, which is the alarm we want.

The path-resolution tests matter as much as the reading ones. The store path is
server configuration, never request input, and these tests hold that line.
"""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path

import pytest

from agent_diary.hermes_reasoning import (
    HERMES_HOME_ENV,
    STATE_DB_ENV,
    ReasoningStoreError,
    StepsResult,
    hermes_home,
    list_sessions,
    read_steps,
    resolve_state_db,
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


@pytest.fixture(autouse=True)
def _clear_path_env(monkeypatch):
    """Keep ambient Hermes configuration out of these tests."""
    monkeypatch.delenv(STATE_DB_ENV, raising=False)
    monkeypatch.delenv(HERMES_HOME_ENV, raising=False)


# ── the read-only guarantee ────────────────────────────────────────────────

def test_the_connection_cannot_write(store: Path) -> None:
    """Read-only is enforced by SQLite, not by our good intentions."""
    from agent_diary.hermes_reasoning import _connect_ro

    with _connect_ro(store) as conn:
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("DELETE FROM messages")


# ── the path is configuration, never request input ─────────────────────────

def test_a_missing_store_is_a_clear_error(tmp_path: Path) -> None:
    with pytest.raises(ReasoningStoreError) as exc:
        resolve_state_db(tmp_path / "nope.db")
    assert "not found" in str(exc.value)


def test_a_symlinked_store_is_refused(tmp_path: Path) -> None:
    """A symlink inside an allowed directory can point anywhere.

    Resolving first and checking the target afterwards would be checking the
    wrong path, so the symlink itself is refused.
    """
    real = tmp_path / "real.db"
    _make_store(real)
    link = tmp_path / "link.db"
    os.symlink(real, link)

    with pytest.raises(ReasoningStoreError) as exc:
        resolve_state_db(link)
    assert "symlink" in str(exc.value)


def test_a_directory_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ReasoningStoreError) as exc:
        resolve_state_db(tmp_path)
    assert "regular file" in str(exc.value)


def test_hermes_home_comes_from_the_environment(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv(HERMES_HOME_ENV, str(tmp_path))
    assert hermes_home() == tmp_path


def test_the_configured_env_path_wins_over_the_home(tmp_path: Path, monkeypatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    _make_store(home / "state.db")
    elsewhere = tmp_path / "custom.db"
    _make_store(elsewhere)

    monkeypatch.setenv(HERMES_HOME_ENV, str(home))
    monkeypatch.setenv(STATE_DB_ENV, str(elsewhere))
    assert resolve_state_db() == elsewhere


def test_the_default_is_hermes_home_state_db(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv(HERMES_HOME_ENV, str(tmp_path))
    _make_store(tmp_path / "state.db")
    assert resolve_state_db() == tmp_path / "state.db"


# ── schema drift fails readably ────────────────────────────────────────────

def test_a_store_with_no_messages_table_is_reported_clearly(tmp_path: Path) -> None:
    db = tmp_path / "state.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE unrelated (id INTEGER)")
    conn.commit()
    conn.close()

    with pytest.raises(ReasoningStoreError) as exc:
        read_steps(db, session_id="x")
    assert "messages" in str(exc.value)


def test_a_renamed_column_is_reported_by_name(tmp_path: Path) -> None:
    """A column rename must not surface as a generic 500 from deeper down."""
    db = tmp_path / "state.db"
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE messages (id INTEGER, session_id TEXT, role TEXT, content TEXT,"
        " tool_call_id TEXT, tool_calls TEXT, tool_name TEXT, timestamp REAL,"
        " reasoning TEXT, thinking_content TEXT)"  # reasoning_content renamed
    )
    conn.commit()
    conn.close()

    with pytest.raises(ReasoningStoreError) as exc:
        list_sessions(db)
    assert "reasoning_content" in str(exc.value)
    assert "schema" in str(exc.value)


# ── reading steps ──────────────────────────────────────────────────────────

def test_a_tool_step_carries_thought_action_and_result(store: Path) -> None:
    steps = read_steps(store, session_id="new").steps
    tool_step = steps[0]
    assert tool_step.thought == "I should check the disk first"
    assert tool_step.tool_name == "terminal"
    assert tool_step.tool_arguments == {"command": "df -h"}
    assert tool_step.result == "/dev/sda1  40G used"


def test_the_visible_reply_is_captured_separately(store: Path) -> None:
    steps = read_steps(store, session_id="new").steps
    reply_step = steps[1]
    assert reply_step.reply == "The disk is nearly full."
    assert reply_step.tool_name is None


def test_a_step_without_reasoning_is_a_gap_not_an_empty_string(store: Path) -> None:
    """None and '' mean different things and must not be conflated."""
    steps = read_steps(store, session_id="new").steps
    assert steps[1].thought is None
    assert steps[1].thought != ""


def test_steps_are_in_chronological_order(store: Path) -> None:
    steps = read_steps(store, session_id="new").steps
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

    steps = read_steps(db, session_id="old").steps
    assert steps[-1].thought == "from the old column"


def test_no_session_id_reads_the_most_recent(store: Path) -> None:
    steps = read_steps(store).steps
    assert steps, "expected the most recent session to be read"
    assert steps[0].message_id in {4, 6}


# ── truncation metadata ────────────────────────────────────────────────────

def test_a_complete_read_is_not_marked_truncated(store: Path) -> None:
    result = read_steps(store, session_id="new", limit=100)
    assert isinstance(result, StepsResult)
    assert result.truncated is False
    assert result.messages_read == 4
    assert result.steps_returned == 2


def test_a_short_window_is_marked_truncated(store: Path) -> None:
    """A caller must be able to tell a cut-off window from a missing result."""
    result = read_steps(store, session_id="new", limit=2)
    assert result.truncated is True
    assert result.messages_read == 2
    assert result.steps_returned == 1


def test_an_empty_session_is_not_reported_as_truncated(store: Path) -> None:
    result = read_steps(store, session_id="does-not-exist", limit=10)
    assert result.steps == []
    assert result.messages_read == 0
    assert result.truncated is False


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
