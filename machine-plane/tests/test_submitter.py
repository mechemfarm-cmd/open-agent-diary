"""The monitored host builds a claim, and holds nothing that could sign it.

The end-to-end test here is the one that matters: a real chain, submitted over the real
contract to a real durable receiver, producing a signature that verifies from public
material alone. Everything before now was two halves that had never met.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from machine_plane.chain import HashChain
from machine_plane.signing import Ed25519Signer, verify
from machine_plane.sink import (
    JsonlCheckpointStore,
    NotarizingReceiver,
    Pending,
    Receipt,
    Rejected,
    UnavailableSink,
)
from machine_plane.submitter import CheckpointSubmitter

CHAIN = "chain-evidence"
GENESIS = "a" * 64


def _chain(count: int = 3) -> HashChain:
    from machine_plane.testing import MockProducer, action_event
    from machine_plane.events import EventType

    raws = [
        action_event(EventType.WRITE_ATTEMPT, target=f"/tmp/f{i}", wall_time=1_700_000_000.0 + i)
        for i in range(count)
    ]
    chain = HashChain()
    for event in MockProducer(raws).events():
        chain.append(event)
    return chain


class TestPayload(unittest.TestCase):
    def setUp(self) -> None:
        self.signer = object()  # not used: the submitter must not need one
        self.sink = UnavailableSink()
        self.submitter = CheckpointSubmitter(
            self.sink, chain_id=CHAIN, genesis_hash=GENESIS, key_id="key1"
        )

    def test_length_and_head_come_from_the_chain(self) -> None:
        chain = _chain(3)
        payload = self.submitter.payload_for(chain, submitted_at=1.0)
        self.assertEqual(payload.length, len(chain))
        self.assertEqual(payload.head_hash, chain.head().hash)

    def test_the_first_claim_has_no_predecessor(self) -> None:
        payload = self.submitter.payload_for(_chain(3), submitted_at=1.0)
        self.assertIsNone(payload.prev_checkpoint_hash)

    def test_the_payload_carries_no_signature(self) -> None:
        """The monitored host submits a claim; it never submits a signature."""
        self.assertNotIn("signature", self.submitter.payload_for(_chain(2), submitted_at=1.0).to_dict())

    def test_a_pending_outcome_does_not_advance_linkage(self) -> None:
        """The next attempt must chain to the same predecessor, not to nothing."""
        outcome = self.submitter.submit(_chain(2), submitted_at=1.0)
        self.assertIsInstance(outcome, Pending)
        self.assertIsNone(self.submitter.last_accepted_payload_hash)


class TestDurableStore(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "checkpoints.ndjson"
        self.signer = Ed25519Signer.generate(Path(self._tmp.name) / "key")

    def receiver(self) -> NotarizingReceiver:
        return NotarizingReceiver(
            chain_id=CHAIN, genesis_hash=GENESIS, signer=self.signer,
            store=JsonlCheckpointStore(self.path),
        )

    def test_an_accepted_checkpoint_is_on_disk_before_the_receipt_returns(self) -> None:
        """Durable commit: the file must already hold the line, not a buffer."""
        receiver = self.receiver()
        submitter = CheckpointSubmitter(receiver, chain_id=CHAIN, genesis_hash=GENESIS,
                                        key_id=receiver.current_key_id)
        outcome = submitter.submit(_chain(3), submitted_at=1.0)
        self.assertIsInstance(outcome, Receipt)
        lines = self.path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 1)
        self.assertEqual(json.loads(lines[0])["payload_hash"], outcome.payload_hash)

    def test_history_survives_a_new_receiver_instance(self) -> None:
        """A restart must not forget what was accepted."""
        first = self.receiver()
        s1 = CheckpointSubmitter(first, chain_id=CHAIN, genesis_hash=GENESIS,
                                 key_id=first.current_key_id)
        s1.submit(_chain(3), submitted_at=1.0)

        restarted = self.receiver()
        self.assertEqual(len(restarted.history), 1)
        self.assertEqual(restarted.history[0].length, 3)

    def test_history_is_append_only(self) -> None:
        receiver = self.receiver()
        submitter = CheckpointSubmitter(receiver, chain_id=CHAIN, genesis_hash=GENESIS,
                                        key_id=receiver.current_key_id)
        submitter.submit(_chain(2), submitted_at=1.0)
        before = self.path.read_text(encoding="utf-8")
        submitter.submit(_chain(4), submitted_at=2.0)
        after = self.path.read_text(encoding="utf-8")
        self.assertTrue(after.startswith(before))

    def test_a_restarted_receiver_still_rejects_a_rollback(self) -> None:
        """Monotonicity must be a property of stored history, not of process memory."""
        first = self.receiver()
        s1 = CheckpointSubmitter(first, chain_id=CHAIN, genesis_hash=GENESIS,
                                 key_id=first.current_key_id)
        s1.submit(_chain(4), submitted_at=1.0)

        restarted = self.receiver()
        s2 = CheckpointSubmitter(restarted, chain_id=CHAIN, genesis_hash=GENESIS,
                                 key_id=restarted.current_key_id)
        outcome = s2.submit(_chain(2), submitted_at=2.0)
        self.assertIsInstance(outcome, Rejected)
        self.assertEqual(outcome.rule, "monotonic")


class TestRetrySafety(unittest.TestCase):
    """A retry after a dropped response must not become a conflict."""

    def test_resubmitting_an_unchanged_chain_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            signer = Ed25519Signer.generate(Path(tmp) / "key")
            receiver = NotarizingReceiver(
                chain_id=CHAIN, genesis_hash=GENESIS, signer=signer,
                store=JsonlCheckpointStore(Path(tmp) / "cp.ndjson"),
            )
            submitter = CheckpointSubmitter(
                receiver, chain_id=CHAIN, genesis_hash=GENESIS,
                key_id=receiver.current_key_id,
            )
            chain = _chain(4)
            first = submitter.submit(chain, submitted_at=1.0)
            self.assertIsInstance(first, Receipt)
            again = submitter.submit(chain, submitted_at=1.0)
            self.assertIsInstance(again, Receipt)
            self.assertEqual(again.payload_hash, first.payload_hash)
            self.assertEqual(len(receiver.history), 1)

    def test_an_unreachable_sink_then_a_retry_still_works(self) -> None:
        """The pending attempt must not poison the next submission."""
        chain = _chain(4)
        submitter = CheckpointSubmitter(
            UnavailableSink(), chain_id=CHAIN, genesis_hash=GENESIS, key_id="k"
        )
        self.assertIsInstance(submitter.submit(chain, submitted_at=1.0), Pending)
        self.assertIsInstance(submitter.submit(chain, submitted_at=1.0), Pending)

    def test_a_changed_chain_builds_a_new_claim(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            signer = Ed25519Signer.generate(Path(tmp) / "key")
            receiver = NotarizingReceiver(
                chain_id=CHAIN, genesis_hash=GENESIS, signer=signer,
                store=JsonlCheckpointStore(Path(tmp) / "cp.ndjson"),
            )
            submitter = CheckpointSubmitter(
                receiver, chain_id=CHAIN, genesis_hash=GENESIS,
                key_id=receiver.current_key_id,
            )
            first = submitter.submit(_chain(4), submitted_at=1.0)
            second = submitter.submit(_chain(6), submitted_at=2.0)
            self.assertIsInstance(first, Receipt)
            self.assertIsInstance(second, Receipt)
            self.assertEqual([r.length for r in receiver.history], [4, 6])


class TestEndToEnd(unittest.TestCase):
    def test_chain_to_signed_checkpoint_verifiable_from_public_material(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            signer = Ed25519Signer.generate(Path(tmp) / "key")
            receiver = NotarizingReceiver(
                chain_id=CHAIN, genesis_hash=GENESIS, signer=signer,
                store=JsonlCheckpointStore(Path(tmp) / "cp.ndjson"),
            )
            submitter = CheckpointSubmitter(
                receiver, chain_id=CHAIN, genesis_hash=GENESIS,
                key_id=receiver.current_key_id,
            )
            chain = _chain(5)
            receipt = submitter.submit(chain, submitted_at=1.0)
            self.assertIsInstance(receipt, Receipt)

            # A verifier holds the receipt and the public key — nothing else.
            from machine_plane.sink import verify_receipt

            self.assertTrue(verify_receipt(receipt))

    def test_an_altered_receipt_does_not_verify(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            signer = Ed25519Signer.generate(Path(tmp) / "key")
            receiver = NotarizingReceiver(
                chain_id=CHAIN, genesis_hash=GENESIS, signer=signer,
                store=JsonlCheckpointStore(Path(tmp) / "cp.ndjson"),
            )
            submitter = CheckpointSubmitter(
                receiver, chain_id=CHAIN, genesis_hash=GENESIS,
                key_id=receiver.current_key_id,
            )
            chain = _chain(5)
            receipt = submitter.submit(chain, submitted_at=1.0)
            self.assertIsInstance(receipt, Receipt)

            from machine_plane.sink import verify_receipt
            from dataclasses import replace

            # Same length, different head: exactly the substitution the signature prevents.
            forged = replace(receipt, head_hash="f" * 64)
            self.assertFalse(verify_receipt(forged))


if __name__ == "__main__":
    unittest.main()
