"""Signing for checkpoints: what makes an off-box checkpoint evidence, or refuses to.

A checkpoint is ``{length, head_hash, taken_at}``. Unsigned, it is only as trustworthy as
the sink it lands in — whoever can write the sink can forge one. That is tolerable for a
same-host sink, which proves nothing anyway (``checkpoints.TrustDomain`` already refuses to
call it evidence). It is not tolerable off-box, which is the only case where a checkpoint
is worth anything at all.

Two properties matter here, and they are **not** the same thing:

- **authenticity** — the checkpoint was produced by the holder of the signing key;
- **non-forgeability by the verifier** — someone holding only public material cannot
  produce a valid signature.

Ed25519 gives both. A shared-secret MAC gives only the first: the verifier holds the same
secret, so it can forge. That distinction is the reason this module implements Ed25519 and
nothing else, and why the absence of a crypto backend is a **refusal** rather than a
downgrade. A silent fallback to a weaker scheme would be precisely the overstatement this
package exists to avoid — and it would be invisible, which is the failure shape we keep
having to design against.

Key custody is a permission boundary, and like every other boundary in this package it is
void if the agent holds root (§1.3 of the design). What this module can do is refuse to
operate with a key that is readable beyond its owner, rather than trusting the operator to
have checked.
"""

from __future__ import annotations

import importlib.util
import json
import os
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

CRYPTO_BACKEND = "cryptography" if importlib.util.find_spec("cryptography") else None


def _ed25519():
    """Import the backend at the point of use, or refuse.

    Imported locally rather than at module scope so that a missing backend is a refusal
    at the call site, not a module that imports cleanly and then quietly degrades.
    """
    if CRYPTO_BACKEND is None:
        raise SigningUnavailable(
            "no Ed25519 backend is installed (pip install cryptography)"
        )
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import (
        Ed25519PrivateKey,
        Ed25519PublicKey,
    )

    return Ed25519PrivateKey, Ed25519PublicKey, InvalidSignature, serialization


class SigningUnavailable(RuntimeError):
    """Raised when signing is requested but no asymmetric backend is installed.

    Deliberately not a silent downgrade. If a caller asks for a signed checkpoint and we
    cannot produce one that a verifier could not forge, the honest answer is to fail.
    """


class KeyCustodyError(RuntimeError):
    """Raised when the signing key is readable beyond its owner."""


def backend_available() -> bool:
    return CRYPTO_BACKEND is not None


class Signer(Protocol):
    """What the checkpoint publisher needs from a signing implementation."""

    @property
    def public_key_hex(self) -> str: ...

    @property
    def key_id(self) -> str: ...

    def sign(self, payload: bytes) -> str: ...


def canonical_bytes(checkpoint) -> bytes:
    """The exact bytes that get signed.

    Defined once, here, so that signing and verification cannot disagree about the
    message — the class of defect that produces a signature which verifies everywhere
    except in production.
    """
    payload = {
        "length": checkpoint.length,
        "head_hash": checkpoint.head_hash,
        "taken_at": checkpoint.taken_at,
    }
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _assert_private_mode(path: Path) -> None:
    """Refuse a key that anyone but its owner can read.

    The check is on group and other bits only. We cannot tell from here which account is
    'the agent', so we assert the property that holds regardless: a signing key readable
    beyond its owner is a key that may already be compromised.
    """
    mode = stat.S_IMODE(path.stat().st_mode)
    if mode & 0o077:
        raise KeyCustodyError(
            f"signing key {path} is mode {oct(mode)}; it must not be readable by group "
            f"or other (expected 0600 or stricter)"
        )


@dataclass
class Ed25519Signer:
    """Signs checkpoints with an Ed25519 private key held in a private file.

    The public key is derived, never supplied, so the two cannot drift apart.
    """

    _key: Any
    _public_hex: str

    @classmethod
    def generate(cls, path: str | os.PathLike[str]) -> "Ed25519Signer":
        """Create a new key at ``path`` with 0600, refusing to overwrite."""
        Ed25519PrivateKey, _pub, _inv, serialization = _ed25519()
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        key = Ed25519PrivateKey.generate()
        raw = key.private_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PrivateFormat.Raw,
            encryption_algorithm=serialization.NoEncryption(),
        )
        # O_EXCL: generating over an existing key would silently invalidate every
        # checkpoint already published under the old one.
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.write(fd, raw)
        finally:
            os.close(fd)
        return cls.from_key_file(target)

    @classmethod
    def from_key_file(cls, path: str | os.PathLike[str]) -> "Ed25519Signer":
        Ed25519PrivateKey, _pub, _inv, serialization = _ed25519()
        source = Path(path)
        _assert_private_mode(source)
        key = Ed25519PrivateKey.from_private_bytes(source.read_bytes())
        public = key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        return cls(_key=key, _public_hex=public.hex())

    @property
    def public_key_hex(self) -> str:
        return self._public_hex

    @property
    def key_id(self) -> str:
        """A short, stable label for the key, safe to publish alongside a checkpoint."""
        import hashlib

        return hashlib.sha256(self._public_hex.encode()).hexdigest()[:16]

    def sign(self, payload: bytes) -> str:
        return self._key.sign(payload).hex()


def verify(payload: bytes, signature_hex: str, public_key_hex: str) -> bool:
    """Verify a signature from public material alone.

    This is the whole point of an asymmetric scheme: the verifier needs nothing secret,
    and therefore cannot forge. Returns False rather than raising, so a caller can treat
    a bad signature as a finding rather than an exception to be caught somewhere.
    """
    _priv, Ed25519PublicKey, InvalidSignature, _ser = _ed25519()
    try:
        public = Ed25519PublicKey.from_public_bytes(bytes.fromhex(public_key_hex))
        public.verify(bytes.fromhex(signature_hex), payload)
    except (InvalidSignature, ValueError):
        return False
    return True
