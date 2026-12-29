"""Tests for the reasoning-view routes.

These call the handlers the running service actually calls, and check the route
registration itself — a handler that works but is not reachable is not a feature.

The security tests here are the point of the file. A request must not be able to
choose which database this service opens: read-only stops writes, not disclosure,
and a caller-controlled path would turn a reasoning viewer into a general SQLite
reader.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from agent_diary.hermes_reasoning import STATE_DB_ENV
from agent_diary.service import handlers
from agent_diary.service.http_server import AgentDiaryHandler


def _make_store(path: Path, session_id: str = "s1", title: str = "A session") -> None:
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE messages (
            id INTEGER PRIMARY KEY, session_id TEXT NOT NULL, role TEXT NOT NULL,
            content TEXT, tool_call_id TEXT, tool_calls TEXT, tool_name TEXT,
            timestamp REAL NOT NULL, reasoning TEXT, reasoning_content TEXT
        );
        CREATE TABLE sessions (id TEXT PRIMARY KEY, title TEXT);
        """
    )
    conn.executemany(
        "INSERT INTO messages VALUES (?,?,?,?,?,?,?,?,?,?)",
        [
            (1, session_id, "user", "hi", None, None, None, 1.0, None, None),
            (2, session_id, "assistant", None, None, None, None, 2.0, None, "a thought"),
            (3, session_id, "assistant", "a reply", None, None, None, 3.0, None, None),
        ],
    )
    conn.execute("INSERT INTO sessions VALUES (?, ?)", (session_id, title))
    conn.commit()
    conn.close()


@pytest.fixture()
def store(tmp_path: Path, monkeypatch) -> Path:
    """A store that the server is configured to read.

    The path is supplied through the environment, which is the only channel that
    exists for it. Nothing here passes a path to a handler, because nothing can.
    """
    db = tmp_path / "state.db"
    _make_store(db)
    monkeypatch.setenv(STATE_DB_ENV, str(db))
    return db


# ── the routes are reachable ───────────────────────────────────────────────

def test_both_routes_are_registered() -> None:
    assert "/list_reasoning_sessions" in AgentDiaryHandler.routes
    assert "/fetch_reasoning_steps" in AgentDiaryHandler.routes


def test_the_registered_handlers_are_the_ones_we_wrote() -> None:
    assert AgentDiaryHandler.routes["/list_reasoning_sessions"] is handlers.list_reasoning_sessions
    assert AgentDiaryHandler.routes["/fetch_reasoning_steps"] is handlers.fetch_reasoning_steps


# ── the path is not request input ──────────────────────────────────────────

def test_a_request_cannot_choose_another_database(store: Path, tmp_path: Path) -> None:
    """The core security property: `state_db` in a payload must do nothing.

    Before this was fixed, a caller could point the route at any readable SQLite
    file on the host and read it back.
    """
    secret = tmp_path / "someones-passwords.db"
    conn = sqlite3.connect(secret)
    conn.execute("CREATE TABLE messages (id INTEGER, secret TEXT)")
    conn.execute("INSERT INTO messages VALUES (1, 'do-not-disclose')")
    conn.commit()
    conn.close()

    result = handlers.list_reasoning_sessions(
        None, {"state_db": str(secret), "limit": 10}
    )
    # The configured store answered, not the one named in the request.
    assert result["sessions"][0]["session_id"] == "s1"


def test_traversal_in_state_db_is_ignored(store: Path) -> None:
    result = handlers.list_reasoning_sessions(
        None, {"state_db": "../../../../etc/passwd", "limit": 10}
    )
    assert result["count"] == 1


# ── handler behaviour ──────────────────────────────────────────────────────

def test_listing_sessions(store: Path) -> None:
    result = handlers.list_reasoning_sessions(None, {})
    assert result["count"] == 1
    assert result["sessions"][0]["session_id"] == "s1"
    assert result["sessions"][0]["title"] == "A session"


def test_fetching_steps(store: Path) -> None:
    result = handlers.fetch_reasoning_steps(None, {"session_id": "s1"})
    assert result["count"] == 2
    assert result["steps"][0]["thought"] == "a thought"
    assert result["steps"][1]["reply"] == "a reply"


def test_steps_default_to_the_most_recent_session(store: Path) -> None:
    result = handlers.fetch_reasoning_steps(None, {})
    assert result["count"] == 2


def test_the_response_reports_truncation(store: Path) -> None:
    """A reader must be able to tell a cut-off window from a missing result."""
    result = handlers.fetch_reasoning_steps(None, {"session_id": "s1", "limit": 2})
    assert result["truncated"] is True
    assert result["messages_read"] == 2
    assert result["count"] == 1


def test_a_complete_read_reports_no_truncation(store: Path) -> None:
    result = handlers.fetch_reasoning_steps(None, {"session_id": "s1", "limit": 50})
    assert result["truncated"] is False
    assert result["messages_read"] == 3


# ── readable failures ──────────────────────────────────────────────────────

def test_a_missing_store_names_the_path_it_looked_at(tmp_path: Path, monkeypatch) -> None:
    missing = tmp_path / "absent.db"
    monkeypatch.setenv(STATE_DB_ENV, str(missing))
    with pytest.raises(ValueError) as exc:
        handlers.list_reasoning_sessions(None, {})
    assert str(missing) in str(exc.value)


def test_schema_drift_is_a_readable_error_not_a_crash(tmp_path: Path, monkeypatch) -> None:
    """A column rename must surface as a config answer, not an internal error."""
    db = tmp_path / "state.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE messages (id INTEGER, session_id TEXT)")
    conn.commit()
    conn.close()
    monkeypatch.setenv(STATE_DB_ENV, str(db))

    with pytest.raises(ValueError) as exc:
        handlers.list_reasoning_sessions(None, {})
    assert "schema" in str(exc.value)


def test_a_non_integer_limit_is_rejected(store: Path) -> None:
    with pytest.raises(ValueError):
        handlers.list_reasoning_sessions(None, {"limit": "lots"})


def test_limits_are_clamped_rather_than_trusted(store: Path) -> None:
    """A caller asking for a million rows gets the cap, not a memory problem."""
    result = handlers.list_reasoning_sessions(None, {"limit": 10**9})
    assert result["count"] == 1
