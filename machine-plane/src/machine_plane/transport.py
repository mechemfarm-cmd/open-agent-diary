"""Restricted transport: how a claim crosses to the checkpoint host.

The contract in ``sink`` is transport-agnostic. This is the first transport, and it is the
smallest thing that can be made write-only: the monitored host runs one command over SSH, the
checkpoint host runs one forced command that reads a claim on stdin and writes an outcome on
stdout. No shell, no PTY, no forwarding.

What the monitored host holds is a submission credential. What it must not have is any way to
list, read, delete or overwrite accepted history — the receiver's stdin/stdout shape is what
makes that true rather than a policy note.

Every failure is ``Pending``, never an exception. A dropped connection, a non-zero exit, a
truncated response and a host that is simply asleep are all the same thing to the caller: the
claim was not recorded, so the product stays at observability. Turning that into an exception
would push callers toward retry loops and, eventually, toward pretending.
"""

from __future__ import annotations

import json
import stat
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

from .sink import (
    CheckpointPayload,
    NotarizingReceiver,
    Outcome,
    Pending,
    Receipt,
    Rejected,
)


# -- the wire format ---------------------------------------------------------


def encode_request(payload: CheckpointPayload) -> str:
    return json.dumps({"payload": payload.to_dict()}, sort_keys=True) + "\n"


def decode_request(text: str) -> CheckpointPayload:
    """Parse a submission. Raises ValueError on anything malformed — the receiver's caller
    decides what an unparseable request means, and it is never 'assume it was fine'."""
    body = json.loads(text)
    if not isinstance(body, dict) or "payload" not in body:
        raise ValueError("request must be an object with a payload")
    return CheckpointPayload(**body["payload"])


def encode_outcome(outcome: Outcome) -> str:
    if isinstance(outcome, Receipt):
        return json.dumps({"outcome": "receipt", "receipt": outcome.to_dict()}, sort_keys=True) + "\n"
    if isinstance(outcome, Pending):
        return json.dumps({"outcome": "pending", "reason": outcome.reason}, sort_keys=True) + "\n"
    return json.dumps(
        {"outcome": "rejected", "rule": outcome.rule, "detail": outcome.detail},
        sort_keys=True,
    ) + "\n"


def decode_outcome(text: str) -> Outcome:
    body = json.loads(text)
    kind = body.get("outcome")
    if kind == "receipt":
        return Receipt(**body["receipt"])
    if kind == "pending":
        return Pending(reason=body.get("reason", "checkpoint host unavailable"))
    if kind == "rejected":
        return Rejected(body["rule"], body["detail"])
    raise ValueError(f"unknown outcome {kind!r}")


# -- the checkpoint host's side ----------------------------------------------


def serve(request_text: str, receiver: NotarizingReceiver) -> str:
    """One request in, one response out. The forced command's entire behaviour."""
    try:
        payload = decode_request(request_text)
    except (ValueError, TypeError) as exc:
        return encode_outcome(Rejected("malformed", str(exc)))
    return encode_outcome(receiver.submit(payload))


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point for the forced command. Configuration is not read from the request."""
    from .signing import Ed25519Signer

    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) != 4:
        print(
            "usage: transport serve <key-file> <chain-id> <genesis-hash> <store-path>",
            file=sys.stderr,
        )
        return 2
    key_file, chain_id, genesis_hash, store_path = argv
    from .sink import JsonlCheckpointStore

    receiver = NotarizingReceiver(
        chain_id=chain_id,
        genesis_hash=genesis_hash,
        signer=Ed25519Signer.from_key_file(key_file),
        store=JsonlCheckpointStore(store_path),
    )
    sys.stdout.write(serve(sys.stdin.read(), receiver))
    return 0


# -- the monitored host's side -----------------------------------------------


def check_identity_file(path: str | os.PathLike[str]) -> Path:
    """The submission credential must exist and be readable only by its owner.

    Checked rather than assumed: an unusable or exposed key would otherwise surface as a
    confusing authentication failure, or as a submission made with the wrong identity.
    """
    key = Path(path)
    if not key.is_file():
        raise FileNotFoundError(f"submission key {key} does not exist")
    mode = stat.S_IMODE(key.stat().st_mode)
    if mode & 0o077:
        raise PermissionError(
            f"submission key {key} is mode {oct(mode)}; it must not be readable by group "
            f"or other (expected 0600 or stricter)"
        )
    return key


def restricted_ssh_command(
    *,
    user: str,
    host: str,
    remote_command: str,
    timeout: int = 15,
    identity_file: str | os.PathLike[str] | None = None,
) -> list[str]:
    """An SSH invocation that can do exactly one thing.

    These options are the transport's security properties, so they are built here rather than
    left to a config file someone may edit: no TTY, no agent forwarding, no port forwarding of
    any kind, batch mode so it can never prompt, and host key checking on.

    ``identity_file`` names the submission credential explicitly. Without it ssh may offer
    whatever identity it prefers, which can select the wrong authorized_keys entry, reach a
    shell-capable account, or fail depending on configuration -- and it voids the credential
    boundary the deployment is meant to prove. ``IdentitiesOnly=yes`` stops ssh offering any
    other key even when the agent holds one.
    """
    command = [
        "ssh",
        "-T",
        "-o", "BatchMode=yes",
        "-o", "RequestTTY=no",
        "-o", "ForwardAgent=no",
        "-o", "ForwardX11=no",
        "-o", "ClearAllForwardings=yes",
        "-o", "StrictHostKeyChecking=yes",
        "-o", f"ConnectTimeout={timeout}",
    ]
    if identity_file is not None:
        key = check_identity_file(identity_file)
        command += ["-i", str(key), "-o", "IdentitiesOnly=yes"]
    command += [f"{user}@{host}", remote_command]
    return command


class SshCheckpointSink:
    """Submits over a restricted SSH command. Every failure is ``Pending``."""

    def __init__(
        self,
        command: Sequence[str],
        *,
        timeout: float = 20.0,
        env: dict[str, str] | None = None,
    ) -> None:
        self.command = list(command)
        self.timeout = timeout
        self.env = env

    def submit(self, payload: CheckpointPayload) -> Outcome:
        try:
            completed = subprocess.run(
                self.command,
                input=encode_request(payload),
                capture_output=True,
                text=True,
                timeout=self.timeout,
                check=False,
                env=self.env,
            )
        except subprocess.TimeoutExpired:
            return Pending(reason="checkpoint host did not respond in time")
        except OSError as exc:
            return Pending(reason=f"transport unavailable: {exc.__class__.__name__}")

        if completed.returncode != 0:
            return Pending(reason=f"transport exited {completed.returncode}")

        try:
            return decode_outcome(completed.stdout)
        except (ValueError, TypeError, KeyError) as exc:
            return Pending(reason=f"unparseable response: {exc}")


if __name__ == "__main__":  # pragma: no cover - exercised via subprocess in tests
    if len(sys.argv) > 1 and sys.argv[1] == "serve":
        raise SystemExit(main(sys.argv[2:]))
    raise SystemExit(2)