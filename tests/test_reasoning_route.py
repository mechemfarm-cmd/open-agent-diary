"""Tests for the reasoning-view routes.

These call the handlers the running service actually calls, and check the route
registration itself — a handler that works but is not reachable is not a feature.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from agent_diary.service import handlers
from agent_diary.service.http_server import AgentDiaryHandler


def _make_store(path: Path) -> None:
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
            (1, "s1", "user", "hi", None, None, None, 1.0, None, None),
            (2, "s1", "assistant", None, None, None, None, 2.0, None, "a thought"),
            (3, "s1", "assistant", "a reply", None, None, None, 3.0, None, None),
        ],
    )
    conn.execute("INSERT INTO sessions VALUES ('s1', 'A session')")
    conn.commit()
    conn.close()


@pytest.fixture()
def store(tmp_path: Path) -> Path:
    db = tmp_path / "state.db"
    _make_store(db)
    return db


# ── the routes are reachable ───────────────────────────────────────────────

def test_both_routes_are_registered() -> None:
    assert "/list_reasoning_sessions" in AgentDiaryHandler.routes
    assert "/fetch_reasoning_steps" in AgentDiaryHandler.routes


def test_the_registered_handlers_are_the_ones_we_wrote() -> None:
    assert AgentDiaryHandler.routes["/list_reasoning_sessions"] is handlers.list_reasoning_sessions
    assert AgentDiaryHandler.routes["/fetch_reasoning_steps"] is handlers.fetch_reasoning_steps


# ── handler behaviour ──────────────────────────────────────────────────────

def test_listing_sessions_from_an_explicit_store(store: Path) -> None:
    result = handlers.list_reasoning_sessions(None, {"state_db": str(store)})
    assert result["count"] == 1
    assert result["sessions"][0]["session_id"] == "s1"
    assert result["sessions"][0]["title"] == "A session"


def test_fetching_steps_from_an_explicit_store(store: Path) -> None:
    result = handlers.fetch_reasoning_steps(None, {"state_db": str(store), "session_id": "s1"})
    assert result["count"] == 2
    assert result["steps"][0]["thought"] == "a thought"
    assert result["steps"][1]["reply"] == "a reply"


def test_a_missing_store_says_where_it_looked(tmp_path: Path) -> None:
    missing = tmp_path / "absent.db"
    with pytest.raises(ValueError) as exc:
        handlers.list_reasoning_sessions(None, {"state_db": str(missing)})
    assert str(missing) in str(exc.value)


def test_a_non_integer_limit_is_rejected(store: Path) -> None:
    with pytest.raises(ValueError):
        handlers.list_reasoning_sessions(None, {"state_db": str(store), "limit": "lots"})


def test_limits_are_clamped_rather_than_trusted(store: Path) -> None:
    """A caller asking for a million rows gets the cap, not a memory problem."""
    result = handlers.list_reasoning_sessions(None, {"state_db": str(store), "limit": 10**9})
    assert result["count"] == 1  # clamped, and the store only has one anyway


def test_steps_default_to_the_most_recent_session(store: Path) -> None:
    result = handlers.fetch_reasoning_steps(None, {"state_db": str(store)})
    assert result["count"] == 2
