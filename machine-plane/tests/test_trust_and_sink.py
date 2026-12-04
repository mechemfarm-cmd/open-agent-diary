"""Notarization, its rules, and the words it is allowed to use.

Two groups of tests, and both are about honesty rather than mechanics:

- the trust states, because a system that says "evidence" when it means "notarized" is the
  failure this project keeps designing against;
- the receiver rules, because a host that signs whatever it is sent is a signing oracle, not
  a checkpoint host.
"""

from __future__ import annotations

import hashlib
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from machine_plane.signing import Ed25519Signer, verify
from machine_plane.sink import verify_receipt
from machine_plane.sink import (
    GENESIS_SENTINEL,
    CheckpointPayload,
    NotarizingReceiver,
    Pending,
    Receipt,
    Rejected,
    UnavailableSink,
)
from machine_plane.trust import (
    AUDIT_LIMITATION,
    LOCAL_ONLY_REASON,
    NOTARIZED_LIMITATION,
    Claim,
    ClaimNotAvailable,
    audit_state,
    state_for,
)

CHAIN = "chain-evidence"
GENESIS = "a" * 64


# -- trust states ------------------------------------------------------------


class TestTrustStates(unittest.TestCase):
    def test_local_only_is_observability(self) -> None:
        state = state_for(sink_configured=False, checkpoint_accepted=False)
        self.assertIs(state.claim, Claim.OBSERVABILITY)
        self.assertFalse(state.is_evidence)

    def test_local_only_reports_the_exact_wording(self) -> None:
        state = state_for(sink_configured=False, checkpoint_accepted=False)
        self.assertEqual(
            state.banner(),
            f"Integrity: OBSERVABILITY ONLY\nReason: {LOCAL_ONLY_REASON}",
        )

    def test_a_configured_sink_that_accepted_nothing_is_still_observability(self) -> None:
        """A sink that has accepted nothing has protected nothing."""
        state = state_for(sink_configured=True, checkpoint_accepted=False)
        self.assertIs(state.claim, Claim.OBSERVABILITY)
        self.assertIn("has not accepted", state.banner())

    def test_notarized_reports_meaning_and_limitation(self) -> None:
        state = state_for(sink_configured=True, checkpoint_accepted=True)
        self.assertIs(state.claim, Claim.NOTARIZED)
        self.assertTrue(state.is_evidence)
        banner = state.banner()
        self.assertIn("Integrity: OFF-BOX NOTARIZED", banner)
        self.assertIn(f"Limitation: {NOTARIZED_LIMITATION}", banner)

    def test_notarized_never_claims_full_audit(self) -> None:
        banner = state_for(sink_configured=True, checkpoint_accepted=True).banner()
        self.assertNotIn("AUDIT", banner.upper().replace("OFF-BOX NOTARIZED", ""))

    def test_audit_is_refused_not_approximated(self) -> None:
        """Asking for the stronger claim must fail, not quietly return the weaker one."""
        with self.assertRaises(ClaimNotAvailable) as caught:
            audit_state()
        self.assertIn(AUDIT_LIMITATION, str(caught.exception))


# -- receiver rules ----------------------------------------------------------


class ReceiverTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.signer = Ed25519Signer.generate(Path(self._tmp.name) / "key")
        self.receiver = NotarizingReceiver(
            chain_id=CHAIN, genesis_hash=GENESIS, signer=self.signer
        )

    def digest(self, label: str) -> str:
        """A plausible chain head: tests must present claims the receiver can believe."""
        return hashlib.sha256(label.encode()).hexdigest()

    def payload(self, *, length: int, head: str = "h1", prev=None, **over) -> CheckpointPayload:
        # `head` is a label and becomes a digest; a head_hash passed through **over is
        # taken literally, so invalid values can be tested as invalid.
        base = dict(
            chain_id=CHAIN,
            key_id=self.receiver.current_key_id,
            length=length,
            head_hash=self.digest(head),
            submitted_at=1_700_000_000.0 + length,
            genesis_hash=GENESIS,
            prev_checkpoint_hash=prev,
        )
        base.update(over)
        return CheckpointPayload(**base)

    def accept_first(self) -> Receipt:
        outcome = self.receiver.submit(self.payload(length=10, head="head10"))
        self.assertIsInstance(outcome, Receipt)
        return outcome  # type: ignore[return-value]


class TestAcceptance(ReceiverTestCase):
    def test_a_valid_checkpoint_is_signed_and_stored(self) -> None:
        receipt = self.accept_first()
        self.assertEqual(len(self.receiver.history), 1)
        self.assertEqual(receipt.length, 10)

    def test_the_signature_verifies_from_public_material(self) -> None:
        """The verifier holds no secret, so it cannot forge. That is the point."""
        receipt = self.accept_first()
        self.assertTrue(verify_receipt(receipt))

    def test_changing_only_the_receipt_time_fails_verification(self) -> None:
        """received_at is the independent timestamp. Unsigned, it proves nothing."""
        receipt = self.accept_first()
        forged = replace(receipt, received_at=receipt.received_at + 86_400)
        self.assertFalse(verify_receipt(forged))

    def test_changing_any_identity_field_fails_verification(self) -> None:
        receipt = self.accept_first()
        for field, value in (
            ("chain_id", "other-chain"),
            ("key_id", "other-key"),
            ("length", 999),
            ("head_hash", "f" * 64),
            ("payload_hash", "e" * 64),
        ):
            with self.subTest(field=field):
                self.assertFalse(verify_receipt(replace(receipt, **{field: value})))

    def test_changing_the_embedded_payload_fails_verification(self) -> None:
        receipt = self.accept_first()
        tampered = dict(receipt.payload)
        tampered["head_hash"] = "f" * 64
        self.assertFalse(verify_receipt(replace(receipt, payload=tampered)))

    def test_received_at_is_the_checkpoint_hosts_clock(self) -> None:
        """The independent timestamp must not be supplied by the party being notarized."""
        receipt = self.receiver.submit(
            self.payload(length=10, head="head10", submitted_at=1000.0)
        )
        self.assertIsInstance(receipt, Receipt)
        self.assertEqual(receipt.submitted_at, 1000.0)
        self.assertGreater(receipt.received_at, 1_600_000_000.0)
        self.assertNotEqual(receipt.received_at, receipt.submitted_at)

    def test_a_tampered_payload_does_not_verify(self) -> None:
        receipt = self.accept_first()
        forged = self.payload(length=10, head="different")
        self.assertFalse(
            verify(forged.canonical_bytes(), receipt.signature, receipt.public_key_hex)
        )


class TestDuplicateAndConflict(ReceiverTestCase):
    def test_an_identical_resubmission_is_idempotent(self) -> None:
        """A retry after a dropped response must not create a second entry."""
        first = self.accept_first()
        again = self.receiver.submit(self.payload(length=10, head="head10"))
        self.assertIsInstance(again, Receipt)
        self.assertEqual(again.payload_hash, first.payload_hash)
        self.assertEqual(len(self.receiver.history), 1)

    def test_a_conflicting_checkpoint_at_the_same_length_is_rejected(self) -> None:
        self.accept_first()
        outcome = self.receiver.submit(self.payload(length=10, head="different"))
        self.assertIsInstance(outcome, Rejected)
        self.assertEqual(outcome.rule, "conflict")
        self.assertEqual(len(self.receiver.history), 1)


class TestMonotonicityAndReplay(ReceiverTestCase):
    def test_a_shorter_checkpoint_is_rejected(self) -> None:
        self.accept_first()
        outcome = self.receiver.submit(self.payload(length=9, head="h9"))
        self.assertIsInstance(outcome, Rejected)
        self.assertEqual(outcome.rule, "monotonic")

    def test_a_replayed_checkpoint_is_rejected(self) -> None:
        """Replay is the classic attempt to overwrite a later state with an earlier one."""
        self.accept_first()
        second = self.receiver.submit(
            self.payload(length=20, head="head20", prev=self.receiver.history[0].payload_hash)
        )
        self.assertIsInstance(second, Receipt)
        replayed = self.receiver.submit(self.payload(length=10, head="head10"))
        self.assertIsInstance(replayed, Rejected)
        self.assertEqual(replayed.rule, "monotonic")
        self.assertEqual(len(self.receiver.history), 2)


class TestValidityFloor(ReceiverTestCase):
    """The first checkpoint is the weakest moment: nothing precedes it to constrain it."""

    def test_a_zero_length_checkpoint_is_rejected(self) -> None:
        outcome = self.receiver.submit(self.payload(length=0))
        self.assertIsInstance(outcome, Rejected)
        self.assertEqual(outcome.rule, "length")

    def test_a_head_hash_that_is_not_a_digest_is_rejected(self) -> None:
        outcome = self.receiver.submit(
            self.payload(length=1, head_hash="x")
        )
        self.assertIsInstance(outcome, Rejected)
        self.assertEqual(outcome.rule, "head_hash")

    def test_a_short_but_hex_looking_head_is_rejected(self) -> None:
        outcome = self.receiver.submit(self.payload(length=1, head_hash="abc123"))
        self.assertIsInstance(outcome, Rejected)
        self.assertEqual(outcome.rule, "head_hash")

    def test_a_plausible_first_checkpoint_is_accepted(self) -> None:
        outcome = self.receiver.submit(self.payload(length=1, head_hash="a" * 64))
        self.assertIsInstance(outcome, Receipt)

    def test_a_rejected_first_claim_does_not_become_the_head(self) -> None:
        """The failure this floor exists for: nonsense becoming the accepted head."""
        self.receiver.submit(self.payload(length=0))
        self.assertEqual(len(self.receiver.history), 0)
        real = self.receiver.submit(self.payload(length=2523, head_hash="b" * 64))
        self.assertIsInstance(real, Receipt)
        self.assertIsNone(real.payload["prev_checkpoint_hash"])


class TestLinkage(ReceiverTestCase):
    def test_a_second_checkpoint_must_link_to_the_first(self) -> None:
        self.accept_first()
        outcome = self.receiver.submit(self.payload(length=20, head="head20", prev="deadbeef"))
        self.assertIsInstance(outcome, Rejected)
        self.assertEqual(outcome.rule, "linkage")

    def test_a_correctly_linked_checkpoint_is_accepted(self) -> None:
        first = self.accept_first()
        outcome = self.receiver.submit(
            self.payload(length=20, head="head20", prev=first.payload_hash)
        )
        self.assertIsInstance(outcome, Receipt)

    def test_the_first_checkpoint_must_not_claim_a_predecessor(self) -> None:
        outcome = self.receiver.submit(
            self.payload(length=10, head="head10", prev="something")
        )
        self.assertIsInstance(outcome, Rejected)
        self.assertEqual(outcome.rule, "linkage")


class TestIdentityChecks(ReceiverTestCase):
    def test_an_unknown_chain_is_rejected(self) -> None:
        outcome = self.receiver.submit(self.payload(length=1, chain_id="other"))
        self.assertIsInstance(outcome, Rejected)
        self.assertEqual(outcome.rule, "chain_id")

    def test_an_unknown_key_is_rejected(self) -> None:
        outcome = self.receiver.submit(self.payload(length=1, key_id="nope"))
        self.assertIsInstance(outcome, Rejected)
        self.assertEqual(outcome.rule, "key_id")

    def test_a_different_genesis_is_rejected(self) -> None:
        """A submission claiming another origin is not this chain's checkpoint."""
        outcome = self.receiver.submit(self.payload(length=1, genesis_hash="b" * 64))
        self.assertIsInstance(outcome, Rejected)
        self.assertEqual(outcome.rule, "genesis")


class TestRotation(ReceiverTestCase):
    def test_rotation_is_explicit_and_retires_the_old_key(self) -> None:
        old_id = self.receiver.current_key_id
        new = Ed25519Signer.generate(Path(self._tmp.name) / "key2")
        self.receiver.rotate(new)
        self.assertIn(old_id, self.receiver.retired_key_ids)
        self.assertEqual(self.receiver.current_key_id, new.key_id)

    def test_rotation_does_not_invalidate_prior_checkpoints(self) -> None:
        """History stays verifiable under the key that signed it."""
        receipt = self.accept_first()
        self.receiver.rotate(Ed25519Signer.generate(Path(self._tmp.name) / "key2"))
        # Historical receipts verify against the public key that signed them.
        self.assertTrue(verify_receipt(receipt))
        self.assertEqual(receipt.key_id, receipt.payload["key_id"])

    def test_a_retired_key_cannot_submit(self) -> None:
        """Accepting one would produce a receipt whose payload and key ids disagree."""
        retired = self.receiver.current_key_id
        self.accept_first()
        new = Ed25519Signer.generate(Path(self._tmp.name) / "key2")
        self.receiver.rotate(new)
        outcome = self.receiver.submit(
            self.payload(length=20, head="head20", key_id=retired)
        )
        self.assertIsInstance(outcome, Rejected)
        self.assertEqual(outcome.rule, "key_id")
        self.assertIn("retired", outcome.detail)

    def test_the_current_key_can_still_submit_after_rotation(self) -> None:
        first = self.accept_first()
        new = Ed25519Signer.generate(Path(self._tmp.name) / "key2")
        self.receiver.rotate(new)
        outcome = self.receiver.submit(
            self.payload(length=20, head="head20", prev=first.payload_hash,
                         key_id=new.key_id)
        )
        self.assertIsInstance(outcome, Receipt)
        self.assertTrue(verify_receipt(outcome))

    def test_new_submissions_use_the_new_key(self) -> None:
        first = self.accept_first()
        new = Ed25519Signer.generate(Path(self._tmp.name) / "key2")
        self.receiver.rotate(new)
        receipt = self.receiver.submit(
            self.payload(length=20, head="head20", prev=first.payload_hash,
                         key_id=new.key_id)
        )
        self.assertIsInstance(receipt, Receipt)
        self.assertEqual(receipt.key_id, new.key_id)


class TestUnavailableSink(unittest.TestCase):
    def test_an_unreachable_host_is_pending_not_an_exception(self) -> None:
        payload = CheckpointPayload(
            chain_id=CHAIN, key_id="k", length=1, head_hash="h",
            submitted_at=1.0, genesis_hash=GENESIS,
        )
        outcome = UnavailableSink().submit(payload)
        self.assertIsInstance(outcome, Pending)

    def test_pending_leaves_the_claim_at_observability(self) -> None:
        state = state_for(sink_configured=True, checkpoint_accepted=False)
        self.assertIs(state.claim, Claim.OBSERVABILITY)


class TestAppendOnly(ReceiverTestCase):
    def test_history_only_grows(self) -> None:
        first = self.accept_first()
        second = self.receiver.submit(
            self.payload(length=20, head="head20", prev=first.payload_hash)
        )
        self.assertIsInstance(second, Receipt)
        self.assertEqual([r.length for r in self.receiver.history], [10, 20])
        # The first receipt is unchanged, by identity.
        self.assertIs(self.receiver.history[0], first)


class TestPayloadIsTheOnlyInput(unittest.TestCase):
    def test_the_payload_has_no_signature_field(self) -> None:
        """The monitored host submits a claim; it does not submit a signature."""
        payload = CheckpointPayload(
            chain_id=CHAIN, key_id="k", length=1, head_hash="h",
            submitted_at=1.0, genesis_hash=GENESIS,
        )
        self.assertNotIn("signature", payload.to_dict())

    def test_genesis_sentinel_is_not_a_real_hash(self) -> None:
        self.assertEqual(GENESIS_SENTINEL, "0" * 64)


if __name__ == "__main__":
    unittest.main()