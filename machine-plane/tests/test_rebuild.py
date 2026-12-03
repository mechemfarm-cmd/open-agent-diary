"""Rebuild transaction, recovery, and byte preservation.

The protocol's value is entirely in what happens when a swap is interrupted. Untested
recovery code is a claim, not a guarantee, so these drive the real functions against a
real filesystem rather than describing intent.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from machine_plane import rebuild


def record(key: str) -> str:
    return json.dumps({"record_key": key, "event": {"kind": "action"}}) + "\n"


class RebuildTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="mp-rebuild-"))
        self.addCleanup(lambda: shutil.rmtree(self.root, ignore_errors=True))
        self.store = self.root / "store"
        self.store.mkdir()
        self.spool = self.root / "spool"
        self.spool.mkdir()
        self.snapshot = self.root / "snapshot.ndjson"
        self.manifest = self.root / "manifest.json"

    def make_corpus(self, specs: list[tuple[str, str, int]]) -> None:
        """specs: (segment, classification, records)."""
        segments = {}
        lines: list[str] = []
        for segment, classification, count in specs:
            offsets = []
            offset = 0
            for index in range(count):
                key = f"recorder:{segment}:{offset}"
                line = record(key)
                lines.append(line)
                offsets.append(offset)
                offset += len(line)
            artifact = self.spool / segment
            artifact_bytes = b""
            if classification == "supported-by-artifact":
                artifact_bytes = ("".join(lines[-count:])).encode("utf-8")
                artifact.write_bytes(artifact_bytes)
            info = {
                "store_records": count,
                "classification": classification,
                "artifact_present": classification in {"supported-by-artifact"},
                "artifact_sha256": (
                    hashlib.sha256(artifact_bytes).hexdigest()
                    if classification == "supported-by-artifact"
                    else None
                ),
                "offsets_on_line_start": count,
            }
            segments[segment] = info
        self.snapshot.write_text("".join(lines), encoding="utf-8")
        payload = {
            "store": str(self.store),
            "store_records": len(lines),
            "segments": segments,
        }
        self.manifest.write_text(json.dumps(payload), encoding="utf-8")

    def live(self, destination: str) -> Path:
        return rebuild.live_path(self.store, destination)

    def aside(self, destination: str, txn_id: str = "t1") -> Path:
        return rebuild.aside_path(self.store, txn_id, destination)

    def plan(self):
        return rebuild.load_plan(
            store=self.store,
            snapshot=self.snapshot,
            manifest_path=self.manifest,
            spool=self.spool,
            verify_artifacts=False,
        )

    def stage(self):
        plan = self.plan()
        staging = self.root / "staging"
        staged, meta = rebuild.stage(self.snapshot, plan, staging)
        return plan, staged, meta, staging


class TestBytePreservation(RebuildTestCase):
    def test_records_move_as_raw_bytes_not_re_encoded(self) -> None:
        """Odd spacing and key order must survive; re-serialising would hide changes."""
        from machine_plane.events import EventType  # noqa: F401  (import cheapness check)

        self.make_corpus([("seg-a", "supported-by-artifact", 2)])
        odd = '{"record_key":  "recorder:seg-b:0",   "event": {"kind":"action"} }\n'
        self.snapshot.write_text(self.snapshot.read_text() + odd, encoding="utf-8")

        segments = json.loads(self.manifest.read_text())["segments"]
        self.spool.joinpath("seg-b").write_text(odd, encoding="utf-8")
        segments["seg-b"] = {
            "store_records": 1,
            "classification": "supported-by-artifact",
            "artifact_present": True,
            "artifact_sha256": hashlib.sha256(odd.encode("utf-8")).hexdigest(),
            "offsets_on_line_start": 1,
        }
        payload = json.loads(self.manifest.read_text())
        payload["segments"] = segments
        payload["store_records"] = 3
        self.manifest.write_text(json.dumps(payload), encoding="utf-8")

        plan, staged, meta, _ = self.stage()
        evidence = next(s for s in staged if s.destination == rebuild.EVIDENCE)
        self.assertIn(odd.strip(), evidence.path.read_text(encoding="utf-8"))

        problems = rebuild.verify(
            self.snapshot, staged, plan, meta, self.store, self.spool
        )
        self.assertEqual(problems, [])


class TestSwapNoReplace(RebuildTestCase):
    def test_an_existing_destination_is_never_overwritten(self) -> None:
        self.make_corpus([("seg-a", "supported-by-artifact", 1)])
        plan, staged, meta, _ = self.stage()

        txn = rebuild.write_transaction(
            self.store,
            plan,
            staged,
            rebuild.Quiescence(lock_path=self.root / "lock", evidence={}),
            {"required_bytes": 0, "free_bytes": 1},
        )
        # A previous generation already occupies the superseded slot the swap must move
        # the live store into. Moving into it would destroy a generation.
        blocked = self.aside(rebuild.EVIDENCE, txn.name)
        blocked.parent.mkdir(parents=True, exist_ok=True)
        blocked.write_text("someone else's generation", encoding="utf-8")
        self.live(rebuild.EVIDENCE).parent.mkdir(parents=True, exist_ok=True)
        self.live(rebuild.EVIDENCE).write_text("current generation", encoding="utf-8")

        with self.assertRaises(rebuild.RebuildRefused):
            rebuild.swap(self.store, txn, staged, txn.name)

        self.assertEqual(
            blocked.read_text(encoding="utf-8"), "someone else's generation"
        )


class TestRecoveryIsProgressAware(RebuildTestCase):
    """Each interrupted state the log can explain must be undone, not refused."""

    def setup_txn(self, progress_lines: list[str]) -> tuple[Path, Path]:
        self.store.joinpath(rebuild.EVIDENCE).mkdir(parents=True)
        self.store.joinpath(rebuild.CONTROL).mkdir(parents=True)
        self.store.joinpath(rebuild.LEGACY).mkdir(parents=True)
        txn = self.store / ".rebuild-txn" / "t1"
        txn.mkdir(parents=True)
        (txn / "txn.json").write_text("{}", encoding="utf-8")
        (txn / "progress.log").write_text(
            "".join(line + "\n" for line in progress_lines), encoding="utf-8"
        )
        superseded = self.store / "superseded-t1"
        superseded.mkdir(parents=True)
        return txn, superseded

    def test_moved_aside_only_is_restored(self) -> None:
        txn, superseded = self.setup_txn(["moved-aside   evidence"])
        self.aside(rebuild.EVIDENCE).parent.mkdir(parents=True, exist_ok=True) or self.aside(rebuild.EVIDENCE).write_text("old", encoding="utf-8")

        result = rebuild.recover(self.store)

        self.assertIn("restored", result)
        self.assertEqual(self.live(rebuild.EVIDENCE).read_text(encoding="utf-8"), "old")

    def test_an_explained_install_is_rolled_back(self) -> None:
        """move-aside then install: the new generation must be removed, the old restored."""
        txn, superseded = self.setup_txn(
            ["moved-aside   evidence", "installed     evidence"]
        )
        self.aside(rebuild.EVIDENCE).parent.mkdir(parents=True, exist_ok=True) or self.aside(rebuild.EVIDENCE).write_text("old", encoding="utf-8")
        self.live(rebuild.EVIDENCE).parent.mkdir(parents=True, exist_ok=True)
        self.live(rebuild.EVIDENCE).write_text("new", encoding="utf-8")

        result = rebuild.recover(self.store)

        self.assertIn(rebuild.EVIDENCE, result)
        self.assertEqual(self.live(rebuild.EVIDENCE).read_text(encoding="utf-8"), "old")

    def test_state_the_log_does_not_explain_is_refused(self) -> None:
        txn, superseded = self.setup_txn([])
        self.aside(rebuild.EVIDENCE).parent.mkdir(parents=True, exist_ok=True) or self.aside(rebuild.EVIDENCE).write_text("old", encoding="utf-8")

        with self.assertRaises(rebuild.RebuildRefused):
            rebuild.recover(self.store)

    def test_out_of_order_progress_is_refused(self) -> None:
        txn, superseded = self.setup_txn(
            ["installed     evidence", "moved-aside   evidence"]
        )
        with self.assertRaises(rebuild.RebuildRefused):
            rebuild.recover(self.store)

    def test_a_completed_transaction_is_left_alone(self) -> None:
        txn, _ = self.setup_txn([])
        (txn / "COMPLETE").write_text("t1", encoding="utf-8")

        self.assertEqual(rebuild.recover(self.store), "nothing to recover")


if __name__ == "__main__":
    unittest.main()

class TestRecoveryValidatesBeforeMutating(RebuildTestCase):
    """A refusal must change nothing. Recovery deletes files, so order matters."""

    def setup_txn(self, progress_lines: list[str]) -> tuple[Path, Path]:
        for destination in rebuild.DESTINATIONS:
            self.live(destination).parent.mkdir(parents=True, exist_ok=True)
        txn = self.store / ".rebuild-txn" / "t1"
        txn.mkdir(parents=True)
        (txn / "txn.json").write_text("{}", encoding="utf-8")
        (txn / "progress.log").write_text(
            "".join(line + "\n" for line in progress_lines), encoding="utf-8"
        )
        superseded = self.store / "superseded-t1"
        superseded.mkdir(parents=True)
        return txn, superseded

    def test_missing_previous_generation_does_not_delete_the_live_one(self) -> None:
        """moved-aside + installed, but the moved copy is gone: the live one is all we have."""
        txn, _superseded = self.setup_txn(
            ["moved-aside   evidence", "installed     evidence"]
        )
        live = self.live(rebuild.EVIDENCE)
        live.parent.mkdir(parents=True, exist_ok=True)
        live.write_text("the only remaining generation", encoding="utf-8")

        with self.assertRaises(rebuild.RebuildRefused):
            rebuild.recover(self.store)

        self.assertTrue(live.exists(), "recovery deleted the only surviving generation")
        self.assertEqual(
            live.read_text(encoding="utf-8"), "the only remaining generation"
        )
        self.assertFalse((txn / "ROLLED_BACK").exists())

    def test_installed_with_a_missing_live_store_is_refused(self) -> None:
        """The log claims an install that is not on disk; that contradicts, not succeeds."""
        txn, _superseded = self.setup_txn(["installed     evidence"])

        with self.assertRaises(rebuild.RebuildRefused):
            rebuild.recover(self.store)

        self.assertFalse(
            (txn / "ROLLED_BACK").exists(),
            "a refused recovery must not be marked rolled back",
        )

    def test_an_explained_rollback_still_works(self) -> None:
        txn, superseded = self.setup_txn(
            ["moved-aside   evidence", "installed     evidence"]
        )
        self.aside(rebuild.EVIDENCE).parent.mkdir(parents=True, exist_ok=True) or self.aside(rebuild.EVIDENCE).write_text("old", encoding="utf-8")
        self.live(rebuild.EVIDENCE).parent.mkdir(parents=True, exist_ok=True)
        self.live(rebuild.EVIDENCE).write_text("new", encoding="utf-8")

        rebuild.recover(self.store)

        self.assertEqual(self.live(rebuild.EVIDENCE).read_text(encoding="utf-8"), "old")
        self.assertTrue((txn / "ROLLED_BACK").exists())

    def test_a_failed_precondition_mutates_nothing_anywhere(self) -> None:
        """One bad destination must stop the whole recovery before any file moves."""
        txn, superseded = self.setup_txn(
            [
                "moved-aside   evidence",
                "moved-aside   legacy",
                "installed     legacy",
            ]
        )
        self.aside(rebuild.EVIDENCE).parent.mkdir(parents=True, exist_ok=True) or self.aside(rebuild.EVIDENCE).write_text("old evidence", encoding="utf-8")
        # legacy says installed but its previous generation is missing.
        self.live(rebuild.LEGACY).parent.mkdir(parents=True, exist_ok=True)
        self.live(rebuild.LEGACY).write_text("new legacy", encoding="utf-8")

        with self.assertRaises(rebuild.RebuildRefused):
            rebuild.recover(self.store)

        # evidence was a valid restore candidate, but must not have been touched.
        self.assertTrue(self.aside(rebuild.EVIDENCE).exists())
        self.assertFalse(self.live(rebuild.EVIDENCE).exists())
        self.assertEqual(self.live(rebuild.LEGACY).read_text(encoding="utf-8"), "new legacy")
        self.assertFalse((txn / "ROLLED_BACK").exists())


class Crash(Exception):
    """Simulated interruption at a durable boundary."""


class TestCrashBoundaries(RebuildTestCase):
    """Every rename boundary, driven by a fault injected at the real step.

    The point is not that swap() can be interrupted — it can — but that any interruption
    leaves exactly one complete generation and is recoverable.
    """

    def build(self) -> tuple[Path, list, Path]:
        self.make_corpus(
            [("seg-ev", "supported-by-artifact", 1), ("seg-lg", "no-artifact", 1)]
        )
        for destination in rebuild.DESTINATIONS:
            path = self.live(destination)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"old {destination}", encoding="utf-8")
        plan = self.plan()
        staged, meta = rebuild.stage(self.snapshot, plan, self.root / "staging")
        txn = rebuild.write_transaction(
            self.store,
            plan,
            staged,
            rebuild.Quiescence(lock_path=self.root / "lock", evidence={}),
            {"required_bytes": 0, "free_bytes": 1},
        )
        return txn, staged, plan

    def crash_at(self, txn, staged, step_number: int) -> None:
        def fault(step: int) -> None:
            if step == step_number:
                raise Crash(f"interrupted after step {step}")

        with self.assertRaises(Crash):
            rebuild.swap(self.store, txn, staged, txn.name, after_step=fault)

    def contents(self) -> dict[str, str]:
        return {
            destination: self.live(destination).read_text(encoding="utf-8")
            for destination in rebuild.DESTINATIONS
            if self.live(destination).exists()
        }

    def test_before_the_manifest_is_durable_nothing_moves(self) -> None:
        self.make_corpus([("seg-ev", "supported-by-artifact", 1)])
        for destination in rebuild.DESTINATIONS:
            path = self.live(destination)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"old {destination}", encoding="utf-8")
        # Staged, but the transaction was never written and swap was never called.
        plan = self.plan()
        rebuild.stage(self.snapshot, plan, self.root / "staging")

        self.assertEqual(rebuild.recover(self.store), "nothing to recover")
        self.assertEqual(
            self.contents()["evidence"], "old evidence", "a live store was touched"
        )

    def test_interrupted_after_moved_aside_restores_the_old_generation(self) -> None:
        txn, staged, _ = self.build()

        self.crash_at(txn, staged, 1)

        rebuild.recover(self.store)
        self.assertEqual(self.contents()["evidence"], "old evidence")
        self.assertEqual(self.contents()["control"], "old control")

    def test_interrupted_after_one_install_restores_every_store(self) -> None:
        txn, staged, _ = self.build()

        self.crash_at(txn, staged, 2)   # evidence installed, control/legacy untouched

        rebuild.recover(self.store)
        self.assertEqual(
            self.contents(),
            {
                "evidence": "old evidence",
                "control": "old control",
                "legacy": "old legacy",
            },
        )

    def test_interrupted_after_all_installs_before_complete_restores_old(self) -> None:
        txn, staged, _ = self.build()

        self.crash_at(txn, staged, 6)   # all six renames done, COMPLETE not written

        rebuild.recover(self.store)
        self.assertEqual(
            self.contents(),
            {
                "evidence": "old evidence",
                "control": "old control",
                "legacy": "old legacy",
            },
        )
        self.assertFalse((txn / "COMPLETE").exists())

    def test_after_complete_the_new_generation_stands(self) -> None:
        txn, staged, _ = self.build()

        rebuild.swap(self.store, txn, staged, txn.name)

        self.assertTrue((txn / "COMPLETE").exists())
        self.assertEqual(rebuild.recover(self.store), "nothing to recover")
        # The new evidence store holds the rebuilt content, not the old placeholder.
        self.assertNotEqual(self.contents()["evidence"], "old evidence")


class TestConsumerPathInvariant(RebuildTestCase):
    """Every destination must be the exact path its importer mode reads.

    The failure this prevents: the rebuild installed to store/evidence/events.ndjson while
    the importer read store/events.ndjson, so the transaction would have reported success
    while changing nothing the system consumes.
    """

    def test_each_destination_matches_what_the_importer_reads(self) -> None:
        for destination in rebuild.DESTINATIONS:
            with self.subTest(destination=destination):
                self.assertEqual(
                    rebuild.live_path(self.store, destination).relative_to(self.store),
                    rebuild.expected_relative_path(destination),
                )

    def test_evidence_keeps_the_top_level_path(self) -> None:
        """The importer already reads it there, and the live file is already there."""
        self.assertEqual(
            rebuild.live_path(self.store, rebuild.EVIDENCE).relative_to(self.store),
            Path("events.ndjson"),
        )

    def test_control_and_legacy_use_their_own_directories(self) -> None:
        self.assertEqual(
            rebuild.live_path(self.store, rebuild.CONTROL).relative_to(self.store),
            Path("control/events.ndjson"),
        )
        self.assertEqual(
            rebuild.live_path(self.store, rebuild.LEGACY).relative_to(self.store),
            Path("legacy/events.ndjson"),
        )

    def test_the_superseded_generation_keeps_the_logical_name(self) -> None:
        """Whatever the live path is, the archive is keyed by destination name."""
        for destination in rebuild.DESTINATIONS:
            with self.subTest(destination=destination):
                self.assertEqual(
                    rebuild.aside_path(self.store, "t9", destination),
                    self.store / "superseded-t9" / destination / "events.ndjson",
                )

    def test_verify_reports_a_destination_the_importer_does_not_read(self) -> None:
        """The invariant must fail loudly if the mapping ever drifts."""
        self.make_corpus([("seg-ev", "supported-by-artifact", 1)])
        plan, staged, meta, _ = self.stage()
        real = rebuild.expected_relative_path

        def drifted(destination: str) -> Path:
            # Simulate the old, wrong layout: everything in its own subdirectory.
            return Path(destination) / "events.ndjson"

        rebuild.expected_relative_path = drifted
        try:
            problems = rebuild.verify(
                self.snapshot, staged, plan, meta, self.store, self.spool
            )
        finally:
            rebuild.expected_relative_path = real

        self.assertTrue(
            any("importer reads" in p for p in problems),
            f"a drifted destination was not reported: {problems}",
        )
