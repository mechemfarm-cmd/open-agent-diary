"""The monitored host must not be able to hold the private key.

Alice's requirement is that the private Ed25519 key exists only on the independent
checkpoint host, and that the monitored host never stores it. That is easy to assert in a
document and easy to violate later by importing the wrong module.

So it is a test. Every module that runs on the monitored host is parsed and checked for an
import of the signing module. This does not prove no key exists — nothing in a unit test can
— but it does prove the code path that would create or load one is not reachable from the
host that is not allowed to have one.

If a future change genuinely needs signing on the monitored host, this test will fail and
force that decision to be made deliberately rather than absorbed by accident.
"""

from __future__ import annotations

import ast
import unittest
from pathlib import Path

PACKAGE = Path(__file__).resolve().parent.parent / "src" / "machine_plane"

#: Modules that execute on the monitored host: the recorder, the ingestion boundary, the
#: local chain, and the store tooling. None of these may reach the signing module.
MONITORED_HOST_MODULES = (
    "recorder.py",
    "recorder_cli.py",
    "importer.py",
    "importer_cli.py",
    "chain.py",
    "chain_store.py",
    "rebuild.py",
    "privacy_scan.py",
    "privacy_gate.py",
    "accounting.py",
    "spool.py",
    "containment.py",
    "retention.py",
    "submitter.py",
    "trust.py",
)


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                names.add(node.module)
            names.update(alias.name for alias in node.names)
    return names


class TestNoPrivateKeyOnMonitoredHost(unittest.TestCase):
    def test_the_modules_exist(self) -> None:
        """A missing module would make the rest of this file pass vacuously."""
        for name in MONITORED_HOST_MODULES:
            with self.subTest(module=name):
                self.assertTrue((PACKAGE / name).is_file(), f"{name} not found")

    def test_no_monitored_host_module_imports_signing(self) -> None:
        offenders = []
        for name in MONITORED_HOST_MODULES:
            imported = _imports(PACKAGE / name)
            if any("signing" in entry for entry in imported):
                offenders.append(f"{name} imports: {sorted(imported)}")
        self.assertEqual(offenders, [], "signing is reachable from the monitored host")

    def test_the_monitored_host_never_generates_or_loads_a_key(self) -> None:
        """Beyond imports: no construction of a signer, and no key-file vocabulary."""
        offenders = []
        for name in MONITORED_HOST_MODULES:
            source = (PACKAGE / name).read_text(encoding="utf-8")
            for forbidden in ("Ed25519Signer", "private_key", "signing_key"):
                if forbidden in source:
                    offenders.append(f"{name} mentions {forbidden!r}")
        self.assertEqual(
            offenders, [], "the monitored host references private-key material"
        )

    def test_signing_is_the_only_module_that_handles_key_bytes(self) -> None:
        """Conversely, private-key material is read or written in exactly one place.

        Naming a signer type is not the same as handling key bytes: the receiver legitimately
        holds a reference to a signer, because that is the role that owns the key. What must
        not exist elsewhere is the code that reads or writes a private key.
        """
        holders = [
            name.name
            for name in PACKAGE.glob("*.py")
            if "from_private_bytes" in name.read_text(encoding="utf-8")
            or "private_bytes(" in name.read_text(encoding="utf-8")
        ]
        self.assertEqual(holders, ["signing.py"])

    def test_the_receiver_only_references_a_signer_it_does_not_own_the_key(self) -> None:
        source = (PACKAGE / "sink.py").read_text(encoding="utf-8")
        for forbidden in ("from_private_bytes", "private_bytes("):
            self.assertNotIn(forbidden, source)


if __name__ == "__main__":
    unittest.main()