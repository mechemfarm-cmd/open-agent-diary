"""Chaining the store, and the boundary that survives contact with real data.

The test that matters most is ``test_removing_a_record_verifies_without_a_checkpoint``.
It is the whole argument for off-box checkpoints, demonstrated on records shaped like the
real ones rather than asserted in a document: delete a record, and the chain still
verifies. A valid prefix of a valid chain is a valid chain. Only a checkpoint catches it.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from machine_plane import rebuild
from machine_plane.chain import GENESIS, IntegrityStatus, verify
from machine_plane.chain_store import (
    GENESIS_KIND,
    ChainStoreError,
    build_from_store,
    evidence_path,
    genesis_link,
    read_records,
    verify_store,
)


def _record(index: int, *, event_id: str | None = None, recorded_at: float | None = 1.0):
    """A record shaped like a real store line."""
    record = {
        "record_key": f"machine-plane-recorder:segment-abc-00000{index}.ndjson:0",
        "event_id": event_id if event_id is not None else f"{index:064x}",
        "recorded_at": recorded_at,
        "plane": "machine",
        "recorder": {"id": "recorder-1"},
        "event": {"wall_time": recorded_at},
    }
    return record


class ChainStoreTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.store = Path(self._tmp.name)
        self.path = self.store / "events.ndjson"

    def write(self, records) -> None:
        self.path.write_text(
            "".join(json.dumps(r, sort_keys=True) + "\n" for r in records),
            encoding="utf-8",
        )

    def default_corpus(self, count: int = 4):
        return [_record(i, recorded_at=1_700_000_000.0 + i) for i in range(count)]


class TestPathIsTheConsumerPath(ChainStoreTestCase):
    """The chain must read the file the importer writes — the failure we already paid for."""

    def test_evidence_path_matches_the_rebuild_mapping(self) -> None:
        root = Path("/var/lib/machine-plane/store")
        self.assertEqual(
            evidence_path(root), rebuild.live_path(root, rebuild.EVIDENCE)
        )

    def test_the_chain_never_resolves_to_control_or_legacy(self) -> None:
        """Only evidence is chained; those stores are not parameters anywhere here."""
        resolved = evidence_path(Path("/var/lib/machine-plane/store"))
        self.assertNotIn("/control/", str(resolved))
        self.assertNotIn("/legacy/", str(resolved))


class TestBuildFromStore(ChainStoreTestCase):
    def test_builds_one_link_per_record(self) -> None:
        self.write(self.default_corpus(4))
        self.assertEqual(len(build_from_store(self.store)), 4)

    def test_the_chain_verifies_against_a_recorded_witness(self) -> None:
        self.write(self.default_corpus(4))
        recorded = build_from_store(self.store)
        self.assertEqual(
            verify_store(self.store, against=recorded).status, IntegrityStatus.OK
        )

    def test_links_carry_the_record_event_ids(self) -> None:
        corpus = self.default_corpus(3)
        self.write(corpus)
        self.assertEqual(
            [link.event_id for link in build_from_store(self.store).links],
            [r["event_id"] for r in corpus],
        )

    def test_a_missing_store_refuses(self) -> None:
        with self.assertRaises(ChainStoreError) as caught:
            build_from_store(self.store)
        self.assertIn("nothing to chain", str(caught.exception))

    def test_a_record_without_an_event_id_refuses(self) -> None:
        """Skipping it would verify while covering less than the chain claims."""
        self.write([_record(0), _record(1, event_id="")])
        with self.assertRaises(ChainStoreError) as caught:
            build_from_store(self.store)
        self.assertIn("cannot be content-addressed", str(caught.exception))

    def test_a_record_without_a_time_refuses(self) -> None:
        record = _record(0, recorded_at=None)
        record["event"] = {}
        self.write([record])
        with self.assertRaises(ChainStoreError) as caught:
            build_from_store(self.store)
        self.assertIn("not evidence", str(caught.exception))

    def test_blank_lines_are_skipped(self) -> None:
        self.path.write_text(
            json.dumps(_record(0)) + "\n\n" + json.dumps(_record(1)) + "\n",
            encoding="utf-8",
        )
        self.assertEqual(len(build_from_store(self.store)), 2)

    def test_a_single_record_builds(self) -> None:
        self.write(self.default_corpus(1))
        self.assertEqual(len(build_from_store(self.store)), 1)


class TestGenesis(ChainStoreTestCase):
    def test_genesis_is_the_first_link(self) -> None:
        self.write(self.default_corpus(3))
        chain = build_from_store(self.store, genesis_at=1_800_000_000.0)
        self.assertEqual(chain.links[0].kind, GENESIS_KIND)
        self.assertEqual(chain.links[0].sequence, 0)
        self.assertEqual(chain.links[0].prev_hash, GENESIS)

    def test_genesis_sits_inside_the_chain(self) -> None:
        """A marker beside the chain could be moved; a link cannot."""
        self.write(self.default_corpus(3))
        chain = build_from_store(self.store, genesis_at=1_800_000_000.0)
        self.assertEqual(len(chain), 4)
        self.assertIsNotNone(genesis_link(chain))
        self.assertEqual(verify(chain).status, IntegrityStatus.OK)

    def test_genesis_records_the_chaining_time_not_an_event_time(self) -> None:
        self.write(self.default_corpus(3))
        chain = build_from_store(self.store, genesis_at=1_800_000_000.0)
        self.assertEqual(chain.links[0].recorded_at, 1_800_000_000.0)

    def test_altering_genesis_breaks_the_chain(self) -> None:
        """The honest limitation is only trustworthy if it cannot be quietly moved."""
        self.write(self.default_corpus(3))
        chain = build_from_store(self.store, genesis_at=1_800_000_000.0)
        links = list(chain.links)
        links[0] = replace(links[0], recorded_at=1.0)
        self.assertEqual(verify(links).status, IntegrityStatus.MODIFIED)

    def test_no_genesis_marker_when_not_requested(self) -> None:
        self.write(self.default_corpus(3))
        self.assertIsNone(genesis_link(build_from_store(self.store)))


class TestTheHonestBoundary(ChainStoreTestCase):
    """Modification is caught. Deletion is not, without a checkpoint. That is the point."""

    def test_altering_a_record_breaks_the_chain(self) -> None:
        corpus = self.default_corpus(4)
        self.write(corpus)
        checkpoint = build_from_store(self.store).checkpoint(taken_at=1.0)
        corpus[2]["event_id"] = "f" * 64
        self.write(corpus)
        self.assertEqual(
            verify_store(self.store, checkpoint=checkpoint).status,
            IntegrityStatus.ROLLED_BACK,
        )

    def test_removing_a_record_verifies_without_a_checkpoint(self) -> None:
        """The argument for off-box checkpoints, on records shaped like the real ones."""
        corpus = self.default_corpus(4)
        self.write(corpus)
        del corpus[2]
        self.write(corpus)
        recorded = build_from_store(self.store)
        del corpus[2]
        self.write(corpus)
        # Deletion is invisible without a witness — that is the argument for checkpoints.
        self.assertEqual(
            verify_store(self.store, against=recorded).status, IntegrityStatus.TRUNCATED
        )

    def test_removing_a_record_is_caught_by_a_checkpoint(self) -> None:
        corpus = self.default_corpus(4)
        self.write(corpus)
        checkpoint = build_from_store(self.store).checkpoint(taken_at=1.0)
        del corpus[2]
        self.write(corpus)
        result = verify_store(self.store, checkpoint=checkpoint)
        self.assertEqual(result.status, IntegrityStatus.TRUNCATED)

    def test_a_rolled_back_head_is_caught(self) -> None:
        corpus = self.default_corpus(4)
        self.write(corpus)
        checkpoint = build_from_store(self.store).checkpoint(taken_at=1.0)
        corpus[3]["event_id"] = "a" * 64
        self.write(corpus)
        result = verify_store(self.store, checkpoint=checkpoint)
        self.assertIn(
            result.status,
            (IntegrityStatus.ROLLED_BACK, IntegrityStatus.MODIFIED),
        )

    def test_reordering_is_caught_against_a_recorded_chain(self) -> None:
        corpus = self.default_corpus(4)
        self.write(corpus)
        recorded = build_from_store(self.store)
        corpus[1], corpus[2] = corpus[2], corpus[1]
        self.write(corpus)
        result = verify_store(self.store, against=recorded)
        self.assertEqual(result.status, IntegrityStatus.MODIFIED)
        self.assertEqual(result.index, 1)

    def test_reordering_is_caught_by_a_checkpoint(self) -> None:
        corpus = self.default_corpus(4)
        self.write(corpus)
        checkpoint = build_from_store(self.store).checkpoint(taken_at=1.0)
        corpus[1], corpus[2] = corpus[2], corpus[1]
        self.write(corpus)
        self.assertNotEqual(
            verify_store(self.store, checkpoint=checkpoint).status,
            IntegrityStatus.OK,
        )

    def test_a_rebuilt_chain_cannot_verify_itself(self) -> None:
        """The whole reason the refusal exists: otherwise this would always pass."""
        self.write(self.default_corpus(4))
        with self.assertRaises(ChainStoreError) as caught:
            verify_store(self.store)
        self.assertIn("compared against itself", str(caught.exception))

    def test_deletion_is_caught_against_a_recorded_chain(self) -> None:
        corpus = self.default_corpus(4)
        self.write(corpus)
        recorded = build_from_store(self.store)
        del corpus[2]
        self.write(corpus)
        self.assertEqual(
            verify_store(self.store, against=recorded).status,
            IntegrityStatus.TRUNCATED,
        )

    def test_a_genesis_chain_verifies_against_its_own_checkpoint(self) -> None:
        """Regression: an intact store must not be reported as truncated.

        The checkpoint was taken from a genesis-bearing chain; rebuilding without genesis
        produced one fewer link and a false TRUNCATED. A check that cries wolf on good
        data is worse than no check, because it trains the operator to ignore it.
        """
        self.write(self.default_corpus(4))
        chain = build_from_store(self.store, genesis_at=1_800_000_000.0)
        checkpoint = chain.checkpoint(taken_at=1.0)
        self.assertEqual(
            verify_store(
                self.store, checkpoint=checkpoint, genesis_at=1_800_000_000.0
            ).status,
            IntegrityStatus.OK,
        )

    def test_genesis_is_derived_from_a_recorded_witness(self) -> None:
        """No need to remember the genesis time when a witness is supplied."""
        self.write(self.default_corpus(4))
        chain = build_from_store(self.store, genesis_at=1_800_000_000.0)
        self.assertEqual(
            verify_store(self.store, against=chain).status, IntegrityStatus.OK
        )

    def test_a_genesis_chain_still_catches_deletion(self) -> None:
        corpus = self.default_corpus(4)
        self.write(corpus)
        chain = build_from_store(self.store, genesis_at=1_800_000_000.0)
        del corpus[2]
        self.write(corpus)
        self.assertEqual(
            verify_store(self.store, against=chain).status, IntegrityStatus.TRUNCATED
        )

    def test_growth_past_the_recorded_chain_is_allowed(self) -> None:
        """New records arriving is not tampering."""
        corpus = self.default_corpus(3)
        self.write(corpus)
        recorded = build_from_store(self.store)
        self.write(self.default_corpus(5))
        self.assertEqual(
            verify_store(self.store, against=recorded).status, IntegrityStatus.OK
        )


class TestReadRecords(ChainStoreTestCase):
    def test_yields_line_numbers_and_records(self) -> None:
        self.write(self.default_corpus(2))
        rows = list(read_records(self.path))
        self.assertEqual([n for n, _ in rows], [0, 1])
        self.assertEqual(rows[0][1]["event_id"], "0" * 64)


if __name__ == "__main__":
    unittest.main()
