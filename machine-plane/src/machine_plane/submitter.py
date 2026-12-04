"""The monitored host's half of notarization: build a claim, send it, hold no key.

This module is the one that runs next to the evidence store. It reads the local chain, builds
the canonical payload, and submits it. It does not sign, cannot sign, and must never import
the signing module — ``tests/test_no_key_on_monitored_host.py`` asserts that by parsing it.

A rejected submission is returned with the rule that refused it rather than retried blindly:
the monitored host can say *why* its checkpoint was not accepted, which is the difference
between a diagnosable system and one that spins.

A pending submission is a state. The caller records it and the product drops its claim to
observability for that interval (``trust.state_for``).
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from .chain import HashChain
from .sink import CheckpointPayload, CheckpointSink, Outcome, Receipt


class CheckpointSubmitter:
    """Produces checkpoint claims for one chain and submits them to a sink."""

    def __init__(
        self,
        sink: CheckpointSink,
        *,
        chain_id: str,
        genesis_hash: str,
        key_id: str,
        state_file: str | os.PathLike[str] | None = None,
    ) -> None:
        self.sink = sink
        self.chain_id = chain_id
        self.genesis_hash = genesis_hash
        self.key_id = key_id
        self.state_file = Path(state_file) if state_file is not None else None
        self._last_submitted: CheckpointPayload | None = None
        # Without this the submitter cannot link after a restart: a fresh instance has no
        # memory of the last accepted checkpoint, so every submission is refused for broken
        # linkage -- permanently, because the transport is write-only and it cannot ask.
        self._last_payload_hash: str | None = self._load_linkage()

    # -- linkage state ---------------------------------------------------

    def _load_linkage(self) -> str | None:
        if self.state_file is None or not self.state_file.is_file():
            return None
        try:
            return json.loads(self.state_file.read_text(encoding="utf-8")).get(
                "last_payload_hash"
            )
        except (OSError, ValueError):
            # Unreadable state is treated as absent. Guessing a predecessor would be worse
            # than refusing: a wrong linkage looks like a conflict against our own history.
            return None

    def _save_linkage(self, payload_hash: str) -> None:
        if self.state_file is None:
            return
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.state_file.with_suffix(self.state_file.suffix + ".tmp")
        with open(temporary, "w", encoding="utf-8") as handle:
            json.dump({"last_payload_hash": payload_hash}, handle, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, self.state_file)

    def adopt_linkage(self, payload_hash: str) -> None:
        """Recover from a lost state file, explicitly.

        The operator supplies the last accepted payload hash, read from the checkpoint
        host's history. This is a deliberate act rather than an automatic guess, because a
        wrong predecessor produces a conflict against our own past.
        """
        self._last_payload_hash = payload_hash
        self._save_linkage(payload_hash)

    def payload_for(
        self, chain: HashChain, *, submitted_at: float | None = None
    ) -> CheckpointPayload:
        """The claim this chain makes right now.

        Length and head come from the chain itself, so the claim cannot describe a state the
        chain is not in.
        """
        checkpoint = chain.checkpoint()
        return CheckpointPayload(
            chain_id=self.chain_id,
            key_id=self.key_id,
            length=checkpoint.length,
            head_hash=checkpoint.head_hash,
            submitted_at=submitted_at if submitted_at is not None else time.time(),
            genesis_hash=self.genesis_hash,
            prev_checkpoint_hash=self._last_payload_hash,
        )

    def submit(
        self, chain: HashChain, *, submitted_at: float | None = None
    ) -> Outcome:
        """Submit the chain's current state.

        A retry must be byte-identical, or the receiver sees a different claim at the same
        length and correctly rejects it as a conflict. Rebuilding the payload after a failed
        or unanswered submission advances the linkage pointer and breaks exactly the retry
        case idempotence exists for. So an unchanged chain resubmits the previous payload
        rather than constructing a new one.
        """
        checkpoint = chain.checkpoint()
        previous = self._last_submitted
        if (
            previous is not None
            and previous.length == checkpoint.length
            and previous.head_hash == checkpoint.head_hash
        ):
            payload = previous
        else:
            payload = self.payload_for(chain, submitted_at=submitted_at)
            self._last_submitted = payload

        outcome = self.sink.submit(payload)
        if isinstance(outcome, Receipt):
            # Only a genuinely accepted checkpoint advances the linkage. A Pending leaves
            # it unchanged so the next attempt chains to the same predecessor. Persisted
            # before returning, so a crash immediately afterwards does not lose it.
            self._last_payload_hash = outcome.payload_hash
            self._save_linkage(outcome.payload_hash)
        return outcome

    @property
    def last_accepted_payload_hash(self) -> str | None:
        return self._last_payload_hash