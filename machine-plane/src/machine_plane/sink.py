"""The checkpoint sink contract, and the receiver rules that stop it being an oracle.

A receiver that signs whatever the monitored host submits is a remote signing oracle: a
compromised agent submits a fabricated checkpoint, collects a signature, and the forgery is
now authenticated. Every rule in :class:`NotarizingReceiver` exists to make that harder, and
the rules are the contract rather than the transport's manners.

What this receiver does **not** do is verify that a checkpoint corresponds to the evidence
chain. It never sees the chain. A checkpoint accepted here is therefore *off-box notarized*
— an independent host recorded and signed this host's claim — and that is a different, weaker
statement than independent audit evidence. ``trust`` enforces that distinction in the words
the product is allowed to use; this module must not be described more strongly than it is.

Durability and transport are the sink's business, not the chain's. The contract requires
that an accepted checkpoint is on durable storage before the receipt is returned — an
acknowledgement for something that could still vanish on power loss is a false claim.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Protocol

GENESIS_SENTINEL = "0" * 64


def _canonical(payload: "CheckpointPayload") -> bytes:
    """One definition of the submitted bytes, so signing and verification agree."""
    return json.dumps(
        {
            "chain_id": payload.chain_id,
            "key_id": payload.key_id,
            "length": payload.length,
            "head_hash": payload.head_hash,
            "submitted_at": payload.submitted_at,
            "genesis_hash": payload.genesis_hash,
            "prev_checkpoint_hash": payload.prev_checkpoint_hash,
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


@dataclass(frozen=True)
class CheckpointPayload:
    """What the monitored host submits. It never contains a signature."""

    chain_id: str
    key_id: str
    length: int
    head_hash: str
    submitted_at: float
    genesis_hash: str = GENESIS_SENTINEL
    prev_checkpoint_hash: str | None = None

    def canonical_bytes(self) -> bytes:
        return _canonical(self)

    @property
    def payload_hash(self) -> str:
        return hashlib.sha256(self.canonical_bytes()).hexdigest()

    def to_dict(self) -> dict:
        return json.loads(self.canonical_bytes())


@dataclass(frozen=True)
class Receipt:
    """Proof that the checkpoint host accepted and signed a submission."""

    chain_id: str
    key_id: str
    length: int
    head_hash: str
    submitted_at: float
    received_at: float
    signature: str
    payload_hash: str
    public_key_hex: str

    def to_dict(self) -> dict:
        return {
            "chain_id": self.chain_id,
            "key_id": self.key_id,
            "length": self.length,
            "head_hash": self.head_hash,
            "submitted_at": self.submitted_at,
            "received_at": self.received_at,
            "signature": self.signature,
            "payload_hash": self.payload_hash,
            "public_key_hex": self.public_key_hex,
        }


@dataclass(frozen=True)
class Pending:
    """The sink could not be reached. A state, not an error."""

    reason: str


@dataclass(frozen=True)
class Rejected:
    """The submission was refused, with the rule that refused it."""

    rule: str
    detail: str


Outcome = Receipt | Pending | Rejected


class CheckpointSink(Protocol):
    """What the chain needs from a checkpoint host, whatever the transport."""

    def submit(self, payload: CheckpointPayload) -> Outcome: ...


class UnavailableSink:
    """A sink that cannot be reached.

    Exists so that "the checkpoint host is asleep" is exercised as the normal state it is,
    rather than being an untested branch that only appears in production overnight.
    """

    def __init__(self, reason: str = "checkpoint host unreachable") -> None:
        self.reason = reason

    def submit(self, payload: CheckpointPayload) -> Outcome:
        return Pending(reason=self.reason)


@dataclass
class NotarizingReceiver:
    """Accepts checkpoints, enforces the rules, signs, and keeps an append-only history.

    ``signer`` is an ``Ed25519Signer`` (or any object with ``sign``, ``public_key_hex`` and
    ``key_id``). It lives here, on the checkpoint host. The monitored host does not hold it.
    """

    chain_id: str
    genesis_hash: str
    signer: object
    history: list[Receipt] = field(default_factory=list)
    retired_key_ids: set[str] = field(default_factory=set)

    # -- helpers ---------------------------------------------------------

    def _last(self) -> Receipt | None:
        return self.history[-1] if self.history else None

    @property
    def current_key_id(self) -> str:
        return self.signer.key_id  # type: ignore[attr-defined]

    # -- rotation --------------------------------------------------------

    def rotate(self, new_signer: object) -> None:
        """Retire the current key and adopt a new one.

        Explicit and versioned. Prior checkpoints stay valid under the key that signed
        them — rotation must not invalidate history, only change which key signs going
        forward.
        """
        self.retired_key_ids.add(self.current_key_id)
        self.signer = new_signer

    # -- the contract ----------------------------------------------------

    def submit(self, payload: CheckpointPayload) -> Outcome:
        if payload.chain_id != self.chain_id:
            return Rejected("chain_id", f"unknown chain {payload.chain_id!r}")
        if payload.key_id not in ({self.current_key_id} | self.retired_key_ids):
            return Rejected("key_id", f"unknown key {payload.key_id!r}")
        if payload.genesis_hash != self.genesis_hash:
            return Rejected(
                "genesis",
                "submission claims a different genesis than the one this key attests",
            )

        last = self._last()

        if last is None:
            if payload.prev_checkpoint_hash not in (None, GENESIS_SENTINEL):
                return Rejected(
                    "linkage", "first checkpoint must not claim a predecessor"
                )
        elif payload.length < last.length:
            return Rejected(
                "monotonic",
                f"length {payload.length} is behind the accepted {last.length}",
            )
        elif payload.length == last.length:
            if (
                payload.head_hash == last.head_hash
                and payload.payload_hash == last.payload_hash
            ):
                # Identical resubmission: idempotent, return the original receipt. A
                # retry after a dropped response must not create a second entry.
                return last
            return Rejected(
                "conflict",
                f"a different checkpoint for length {payload.length} was already "
                f"accepted",
            )
        else:  # payload.length > last.length
            if payload.prev_checkpoint_hash != last.payload_hash:
                return Rejected(
                    "linkage",
                    "submission does not link to the last accepted checkpoint",
                )

        signature = self.signer.sign(payload.canonical_bytes())  # type: ignore[attr-defined]
        receipt = Receipt(
            chain_id=payload.chain_id,
            key_id=self.current_key_id,
            length=payload.length,
            head_hash=payload.head_hash,
            submitted_at=payload.submitted_at,
            received_at=payload.submitted_at,
            signature=signature,
            payload_hash=payload.payload_hash,
            public_key_hex=self.signer.public_key_hex,  # type: ignore[attr-defined]
        )
        self.history.append(receipt)
        return receipt

    # -- what a verifier needs ------------------------------------------

    def public_key_hex(self) -> str:
        return self.signer.public_key_hex  # type: ignore[attr-defined]