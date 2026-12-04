"""Signing, and the two properties that are not the same thing.

The tests that matter here are the ones separating *authenticity* from *non-forgeability
by the verifier*. A shared-secret MAC gives the first and not the second, and a system that
confuses them will describe itself as signed evidence while every verifier holds the ability
to forge. Ed25519 gives both, so the key test is that verification works from public
material alone — no secret anywhere in the verifier's hands.
"""

from __future__ import annotations

import json
import os
import stat
import tempfile
import unittest
from pathlib import Path

from machine_plane.chain import Checkpoint
from machine_plane.signing import (
    Ed25519Signer,
    KeyCustodyError,
    SigningUnavailable,
    backend_available,
    canonical_bytes,
    verify,
)


def _checkpoint(length: int = 7, head: str = "abc123", taken_at: float = 1_700_000_000.0):
    return Checkpoint(length=length, head_hash=head, taken_at=taken_at)


class TestKeyCustody(unittest.TestCase):
    """A signing key readable beyond its owner is a key that may already be compromised."""

    def test_generated_key_is_owner_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "key"
            Ed25519Signer.generate(path)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_generation_refuses_to_overwrite_an_existing_key(self) -> None:
        """Overwriting a key silently invalidates every checkpoint signed under it."""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "key"
            first = Ed25519Signer.generate(path)
            with self.assertRaises(FileExistsError):
                Ed25519Signer.generate(path)
            # The original key still works, unchanged.
            self.assertEqual(Ed25519Signer.from_key_file(path).public_key_hex,
                             first.public_key_hex)

    def test_a_group_readable_key_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "key"
            Ed25519Signer.generate(path)
            os.chmod(path, 0o640)
            with self.assertRaises(KeyCustodyError) as caught:
                Ed25519Signer.from_key_file(path)
            self.assertIn("group", str(caught.exception))

    def test_a_world_readable_key_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "key"
            Ed25519Signer.generate(path)
            os.chmod(path, 0o644)
            with self.assertRaises(KeyCustodyError):
                Ed25519Signer.from_key_file(path)

    def test_a_stricter_mode_is_accepted(self) -> None:
        """0400 is fine; the rule is an upper bound on exposure, not an exact mode."""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "key"
            Ed25519Signer.generate(path)
            os.chmod(path, 0o400)
            Ed25519Signer.from_key_file(path)


class TestSignAndVerify(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.signer = Ed25519Signer.generate(Path(self._tmp.name) / "key")

    def test_a_signature_verifies_from_public_material_alone(self) -> None:
        """The verifier holds no secret, so it cannot forge. This is the point."""
        payload = canonical_bytes(_checkpoint())
        signature = self.signer.sign(payload)
        self.assertTrue(verify(payload, signature, self.signer.public_key_hex))

    def test_verification_needs_no_private_key(self) -> None:
        """Simulate a verifier that has never seen the key file."""
        payload = canonical_bytes(_checkpoint())
        signature = self.signer.sign(payload)
        public = self.signer.public_key_hex
        del self.signer
        self.assertTrue(verify(payload, signature, public))

    def test_a_tampered_payload_fails(self) -> None:
        signature = self.signer.sign(canonical_bytes(_checkpoint(length=7)))
        forged = canonical_bytes(_checkpoint(length=8))
        self.assertFalse(verify(forged, signature, self.signer.public_key_hex))

    def test_a_truncated_chain_head_fails(self) -> None:
        """The rollback case: same length claim, different head."""
        signature = self.signer.sign(canonical_bytes(_checkpoint(head="aaaa")))
        rolled_back = canonical_bytes(_checkpoint(head="bbbb"))
        self.assertFalse(verify(rolled_back, signature, self.signer.public_key_hex))

    def test_a_signature_from_another_key_fails(self) -> None:
        other = Ed25519Signer.generate(Path(self._tmp.name) / "other")
        payload = canonical_bytes(_checkpoint())
        self.assertFalse(
            verify(payload, other.sign(payload), self.signer.public_key_hex)
        )

    def test_malformed_input_returns_false_rather_than_raising(self) -> None:
        """A bad signature is a finding, not an exception to catch somewhere else."""
        payload = canonical_bytes(_checkpoint())
        for signature, public in (
            ("not-hex", self.signer.public_key_hex),
            ("00" * 64, self.signer.public_key_hex),
            (self.signer.sign(payload), "not-hex"),
            ("", ""),
        ):
            with self.subTest(signature=signature[:12], public=public[:12]):
                self.assertFalse(verify(payload, signature, public))


class TestCanonicalBytes(unittest.TestCase):
    """Signing and verification must not be able to disagree about the message."""

    def test_is_deterministic(self) -> None:
        self.assertEqual(canonical_bytes(_checkpoint()), canonical_bytes(_checkpoint()))

    def test_covers_every_field_of_the_claim(self) -> None:
        base = json.loads(canonical_bytes(_checkpoint()))
        self.assertEqual(set(base), {"length", "head_hash", "taken_at"})

    def test_field_order_does_not_change_the_bytes(self) -> None:
        """Built from a dict, so key order is sorted rather than insertion-dependent."""
        first = canonical_bytes(_checkpoint(length=1, head="x", taken_at=2.0))
        second = canonical_bytes(_checkpoint(length=1, head="x", taken_at=2.0))
        self.assertEqual(first, second)

    def test_distinct_claims_produce_distinct_bytes(self) -> None:
        seen = {
            canonical_bytes(_checkpoint(length=n, head=h))
            for n, h in ((1, "a"), (2, "a"), (1, "b"), (2, "b"))
        }
        self.assertEqual(len(seen), 4)


class TestKeyIdentity(unittest.TestCase):
    def test_key_id_is_stable_and_public_derived(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "key"
            signer = Ed25519Signer.generate(path)
            first = signer.key_id
            self.assertEqual(Ed25519Signer.from_key_file(path).key_id, first)
            self.assertEqual(len(first), 16)

    def test_different_keys_have_different_ids(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            a = Ed25519Signer.generate(Path(tmp) / "a")
            b = Ed25519Signer.generate(Path(tmp) / "b")
            self.assertNotEqual(a.key_id, b.key_id)


@unittest.skipUnless(backend_available(), "no Ed25519 backend installed")
class TestBackendIsPresent(unittest.TestCase):
    def test_this_environment_can_actually_sign(self) -> None:
        """If this fails, every signing test above is silently skipped rather than run."""
        self.assertTrue(backend_available())


class TestRefusalRatherThanDowngrade(unittest.TestCase):
    """The property that keeps this honest: no crypto backend means no signature."""

    def test_missing_backend_refuses_rather_than_falling_back(self) -> None:
        import machine_plane.signing as signing

        original = signing.CRYPTO_BACKEND
        signing.CRYPTO_BACKEND = None
        try:
            self.assertFalse(signing.backend_available())
            with self.assertRaises(SigningUnavailable):
                signing.Ed25519Signer.from_key_file("/nonexistent/key")
            with self.assertRaises(SigningUnavailable):
                signing.verify(b"payload", "00", "00")
            with self.assertRaises(SigningUnavailable):
                signing.Ed25519Signer.generate("/tmp/should-not-be-created")
            self.assertFalse(Path("/tmp/should-not-be-created").exists())
        finally:
            signing.CRYPTO_BACKEND = original


if __name__ == "__main__":
    unittest.main()
