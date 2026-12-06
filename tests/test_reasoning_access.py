"""Tests for the reasoning access boundary.

Reasoning is loopback by default. These tests exist because the default is the
security property: a future change that widens access without meaning to should
fail here rather than quietly expose the most candid content in the service.
"""

from __future__ import annotations

import pytest

from agent_diary.reasoning_access import (
    REASONING_ACCESS_ENV,
    access_mode,
    check_access,
    is_loopback_address,
)


@pytest.fixture(autouse=True)
def _clear_env(monkeypatch):
    monkeypatch.delenv(REASONING_ACCESS_ENV, raising=False)


# ── the default is the point ───────────────────────────────────────────────

def test_default_mode_is_loopback() -> None:
    assert access_mode() == "loopback"


def test_a_remote_client_is_refused_by_default() -> None:
    allowed, reason = check_access("192.168.178.40")
    assert allowed is False
    assert "loopback" in reason


def test_a_loopback_client_is_allowed_by_default() -> None:
    allowed, _ = check_access("127.0.0.1")
    assert allowed is True


def test_an_unrecognised_mode_falls_back_to_loopback(monkeypatch) -> None:
    """A typo must not widen access to the most sensitive surface."""
    monkeypatch.setenv(REASONING_ACCESS_ENV, "lann")
    assert access_mode() == "loopback"
    assert check_access("192.168.178.40")[0] is False


# ── explicit modes ─────────────────────────────────────────────────────────

def test_off_refuses_even_loopback(monkeypatch) -> None:
    monkeypatch.setenv(REASONING_ACCESS_ENV, "off")
    allowed, reason = check_access("127.0.0.1")
    assert allowed is False
    assert "disabled" in reason


def test_lan_allows_a_remote_client_only_when_asked(monkeypatch) -> None:
    monkeypatch.setenv(REASONING_ACCESS_ENV, "lan")
    assert check_access("192.168.178.40")[0] is True


def test_mode_is_case_and_space_insensitive(monkeypatch) -> None:
    monkeypatch.setenv(REASONING_ACCESS_ENV, "  LAN  ")
    assert access_mode() == "lan"


# ── loopback detection ─────────────────────────────────────────────────────

@pytest.mark.parametrize(
    "host,expected",
    [
        ("127.0.0.1", True),
        ("127.1.2.3", True),          # the whole 127/8 block
        ("::1", True),
        ("::ffff:127.0.0.1", True),   # IPv4-mapped loopback
        ("192.168.178.40", False),
        ("10.0.0.5", False),
        ("::ffff:192.168.178.40", False),
        ("", False),
        (None, False),
        ("not-an-address", False),
    ],
)
def test_loopback_detection(host, expected) -> None:
    assert is_loopback_address(host) is expected


def test_the_refusal_says_how_to_change_it() -> None:
    """A 403 that only says 'forbidden' costs the operator a search."""
    _allowed, reason = check_access("192.168.178.40")
    assert REASONING_ACCESS_ENV in reason
