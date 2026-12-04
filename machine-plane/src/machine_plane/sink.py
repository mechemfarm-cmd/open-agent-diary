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
import os
import re
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Protocol

GENESIS_SENTINEL = "0" * 64

_DIGEST = re.compile(r"\A[0-9a-f]{64}\Z")


def is_digest(value: str) -> bool:
    """A content-derived hash is a SHA-256 digest, and nothing else is."""
    return isinstance(value, str) and bool(_DIGEST.match(value))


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
    payload: dict

    def signable_bytes(self) -> bytes:
        """The bytes the signature covers: this receipt, minus the signature itself.

        Signing only the payload left every other field unsigned -- received_at included,
        which is the independent timestamp notarization exists to provide. A receipt whose
        signature does not cover the receipt is a proof of something adjacent to the claim.
        """
        body = self.to_dict()
        body.pop("signature", None)
        body.pop("public_key_hex", None)
        return json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")

    def to_dict(self) -> dict:
        return {
            "payload": self.payload,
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


class CheckpointStore(Protocol):
    """Append-only storage for accepted checkpoints.

    ``append`` must be durable before it returns. A receipt acknowledges that a checkpoint
    exists somewhere that survives power loss; returning one for a line still sitting in a
    buffer is a false claim, and the failure would only show up after the crash it was meant
    to protect against.
    """

    def append(self, receipt: Receipt) -> None: ...

    def history(self) -> tuple[Receipt, ...]: ...


class MemoryCheckpointStore:
    """Non-durable, for tests and for the default receiver. Says so in its name."""

    def __init__(self) -> None:
        self._receipts: list[Receipt] = []

    def append(self, receipt: Receipt) -> None:
        self._receipts.append(receipt)

    def history(self) -> tuple[Receipt, ...]:
        return tuple(self._receipts)


class JsonlCheckpointStore:
    """Append-only ndjson, fsynced before ``append`` returns.

    Never truncates, never rewrites: history is opened O_APPEND and each line is flushed and
    fsynced, then the directory is fsynced on creation so the file itself is durable rather
    than merely its contents.
    """

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = Path(path)
        self._created = self.path.exists()

    def append(self, receipt: Receipt) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(receipt.to_dict(), sort_keys=True) + "\n"
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            os.write(fd, line.encode("utf-8"))
            os.fsync(fd)
        finally:
            os.close(fd)
        if not self._created:
            self._created = True
            dir_fd = os.open(self.path.parent, os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)

    def history(self) -> tuple[Receipt, ...]:
        if not self.path.exists():
            return ()
        with open(self.path, "r", encoding="utf-8") as handle:
            return tuple(
                Receipt(**json.loads(line)) for line in handle if line.strip()
            )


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
    store: "CheckpointStore | None" = None
    retired_key_ids: set[str] = field(default_factory=set)

    def __post_init__(self) -> None:
        if self.store is None:
            self.store = MemoryCheckpointStore()

    # -- helpers ---------------------------------------------------------

    @property
    def history(self) -> tuple[Receipt, ...]:
        """Accepted checkpoints, oldest first, from the store."""
        return self.store.history()  # type: ignore[union-attr]

    def _last(self) -> Receipt | None:
        history = self.history
        return history[-1] if history else None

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
        if payload.key_id in self.retired_key_ids:
            # A retired key must not submit. Accepting one and then signing with the current
            # key produces a receipt whose payload and receipt key ids disagree -- a receipt
            # that fails its own verification.
            return Rejected(
                "key_id",
                f"key {payload.key_id!r} is retired; only the current submission key is "
                f"accepted",
            )
        if payload.key_id != self.current_key_id:
            return Rejected("key_id", f"unknown key {payload.key_id!r}")
        if payload.genesis_hash != self.genesis_hash:
            return Rejected(
                "genesis",
                "submission claims a different genesis than the one this key attests",
            )

        # Validity floor. Without it the receiver accepted a first checkpoint of length 0
        # with a head hash of "x" -- nonsense that then became the accepted head, so the
        # real submission arrived with no predecessor and was rejected for broken linkage.
        # A first checkpoint is the weakest moment in the protocol: nothing precedes it, so
        # nothing constrains it. It needs constraints of its own.
        if payload.length < 1:
            return Rejected(
                "length", "a checkpoint of length 0 describes no chain"
            )
        if not is_digest(payload.head_hash):
            return Rejected(
                "head_hash",
                "head hash is not a SHA-256 digest, so it cannot be a chain head",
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

        receipt = Receipt(
            chain_id=payload.chain_id,
            key_id=self.current_key_id,
            length=payload.length,
            head_hash=payload.head_hash,
            submitted_at=payload.submitted_at,
            # The receiver's own clock. Copying the submitter's would make the "independent
            # timestamp" the one thing notarization exists to provide, supplied by the party
            # being notarized.
            received_at=time.time(),
            signature="",
            payload_hash=payload.payload_hash,
            public_key_hex=self.signer.public_key_hex,  # type: ignore[attr-defined]
            payload=payload.to_dict(),
        )
        # Sign the receipt itself, so every field it shows is covered by the proof.
        receipt = replace(
            receipt, signature=self.signer.sign(receipt.signable_bytes())  # type: ignore[attr-defined]
        )

        # Durable before acknowledging. If this raises, no receipt is returned.
        self.store.append(receipt)  # type: ignore[union-attr]
        return receipt

    # -- what a verifier needs ------------------------------------------

    def public_key_hex(self) -> str:
        return self.signer.public_key_hex  # type: ignore[attr-defined]


def payload_of(receipt: Receipt) -> CheckpointPayload:
    """The claim a receipt attests, reconstructed from the receipt alone."""
    return CheckpointPayload(**receipt.payload)


def verify_receipt(receipt: Receipt) -> bool:
    """Check a receipt using only what the receipt carries.

    The signature covers the whole receipt — payload, receipt time, and key identity — so a
    change to any field it displays invalidates it. Signing only the payload left the
    independent timestamp and the identity fields unsigned: the proof would have been of
    something adjacent to the claim, which is the most misleading kind of proof.
    """
    if not verify_payload(
        receipt.signable_bytes(), receipt.signature, receipt.public_key_hex
    ):
        return False
    # Belt and braces: the embedded payload must still hash to the recorded payload hash.
    # The signature already covers both, so this catches a construction bug, not an attack.
    return receipt.payload_hash == payload_of(receipt).payload_hash


def verify_payload(payload: bytes, signature: str, public_key_hex: str) -> bool:
    """Deferred to the signing module so signature checking has one implementation."""
    from .signing import verify

    return verify(payload, signature, public_key_hex)