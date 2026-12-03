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

import time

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
    ) -> None:
        self.sink = sink
        self.chain_id = chain_id
        self.genesis_hash = genesis_hash
        self.key_id = key_id
        self._last_payload_hash: str | None = None
        self._last_submitted: CheckpointPayload | None = None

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
            # it unchanged so the next attempt chains to the same predecessor.
            self._last_payload_hash = outcome.payload_hash
        return outcome

    @property
    def last_accepted_payload_hash(self) -> str | None:
        return self._last_payload_hash