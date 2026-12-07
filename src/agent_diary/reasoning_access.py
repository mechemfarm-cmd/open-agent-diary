"""Who may read the reasoning view.

Reasoning is a more candid content class than the rest of the diary. A visible
reply is written to be read by someone; reasoning is written for the model itself,
and tool arguments and results are whatever the tools were handed — which can
include credentials, personal data, or private prompts. The same unauthenticated
LAN exposure that is merely uncomfortable for a diary is a different proposition
for this.

So reasoning is **loopback by default**, and reaching it from another machine is an
explicit operator decision rather than a consequence of how the diary happens to
be bound. A local-network bind without authentication is not the same thing as
private local access.

Modes, set with ``AGENT_DIARY_REASONING_ACCESS``:

- ``loopback`` (default) — only clients on the loopback interface.
- ``off`` — the routes refuse everyone, including loopback.
- ``lan`` — any client that can reach the service. Explicit opt-in.

The mode is reported by ``/status`` so the UI can display it. A page that shows
private reasoning without saying who else can see it is leaving the reader to
guess, and the honest answer is not obvious.
"""

from __future__ import annotations

import ipaddress
import os

__all__ = [
    "REASONING_ACCESS_ENV",
    "ACCESS_MODES",
    "DEFAULT_MODE",
    "access_mode",
    "is_loopback_address",
    "check_access",
]

REASONING_ACCESS_ENV = "AGENT_DIARY_REASONING_ACCESS"
ACCESS_MODES = ("off", "loopback", "lan")
DEFAULT_MODE = "loopback"


def access_mode() -> str:
    """The configured mode. An unrecognised value falls back to the safe default.

    Failing closed matters here: a typo in an environment variable should not
    silently widen access to the most sensitive surface in the service.
    """
    raw = (os.environ.get(REASONING_ACCESS_ENV) or "").strip().lower()
    return raw if raw in ACCESS_MODES else DEFAULT_MODE


def is_loopback_address(host: str | None) -> bool:
    """True for 127.0.0.0/8, ::1, and IPv4-mapped loopback."""
    if not host:
        return False
    candidate = host
    # An IPv6 client may arrive as "::ffff:127.0.0.1".
    if candidate.startswith("::ffff:"):
        candidate = candidate[len("::ffff:") :]
    try:
        return ipaddress.ip_address(candidate).is_loopback
    except ValueError:
        return False


def check_access(client_host: str | None, mode: str | None = None) -> tuple[bool, str]:
    """Decide whether this client may read reasoning.

    Returns ``(allowed, reason)``. The reason is returned rather than logged so
    the caller can put it in the refusal — a 403 that says "loopback only" is
    actionable; one that says "forbidden" is not.
    """
    mode = mode or access_mode()
    if mode == "off":
        return False, "reasoning access is disabled (AGENT_DIARY_REASONING_ACCESS=off)"
    if mode == "lan":
        return True, "lan"
    if is_loopback_address(client_host):
        return True, "loopback"
    return False, (
        "reasoning is available on loopback only; set "
        f"{REASONING_ACCESS_ENV}=lan to allow network access"
    )
