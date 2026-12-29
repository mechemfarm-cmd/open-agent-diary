from __future__ import annotations

import json
import unittest
from pathlib import Path

from agent_diary.analytics.semantic_situations import compare_semantic_retrieval, load_semantic_evaluation_cases

FIXTURE = Path(__file__).parent / "fixtures" / "semantic-situations.jsonl"


class TestSemanticEvaluationFixture(unittest.TestCase):
    def test_fixture_loader_validates_schema_unique_ids_and_allowed_purposes(self):
        cases = load_semantic_evaluation_cases(FIXTURE)

        self.assertGreaterEqual(len(cases), 10)
        self.assertEqual(len({case.case_id for case in cases}), len(cases))
        self.assertEqual({case.purpose for case in cases}, {"current_status", "decision_rationale", "next_action"})
        for case in cases:
            self.assertTrue(case.query)
            self.assertTrue(case.expected_elements)
            self.assertTrue(case.required_source_refs)
            self.assertIsInstance(case.known_traps, list)

    def test_fixture_is_synthetic_and_avoids_private_identifiers(self):
        raw = FIXTURE.read_text(encoding="utf-8")

        # The tokens themselves are private, so they are not written here. They come
        # from the local, untracked denylist that scripts/check-public-tree.sh uses.
        # Without that file the scan cannot know them, so the assertion is skipped
        # rather than silently passing on an empty list.
        denylist = Path(__file__).resolve().parents[1] / "scripts" / "public-tree-denylist.local"
        if not denylist.is_file():
            self.skipTest("no local denylist present; cannot check for private identifiers")

        tokens = []
        for line in denylist.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            literal = line.replace("\\b", "").strip("()")
            tokens.extend(part for part in literal.split("|") if part)

        self.assertTrue(tokens, "denylist is present but yielded no tokens to check")
        for token in tokens:
            self.assertNotIn(token, raw)

    def test_loader_rejects_duplicate_case_ids(self):
        first = json.loads(FIXTURE.read_text(encoding="utf-8").splitlines()[0])
        duplicate_path = FIXTURE.parent / "_duplicate-semantic-case.tmp.jsonl"
        duplicate_path.write_text(json.dumps(first) + "\n" + json.dumps(first) + "\n", encoding="utf-8")
        try:
            with self.assertRaises(ValueError):
                load_semantic_evaluation_cases(duplicate_path)
        finally:
            duplicate_path.unlink(missing_ok=True)

    def test_comparison_metrics_measure_baseline_and_situation_outputs(self):
        case = load_semantic_evaluation_cases(FIXTURE)[0]

        metrics = compare_semantic_retrieval(
            case,
            baseline_text="Project Atlas once ran on Server Alpha.",
            situation_text="Current host is Server Beta. Older Server Alpha host is superseded. [raw_entry:atlas-current] [raw_entry:atlas-old]",
            situation_source_refs=["raw_entry:atlas-current", "raw_entry:atlas-old"],
            unsupported_claims=["unlinked claim"],
        )

        self.assertEqual(metrics.case_id, case.case_id)
        self.assertEqual(metrics.required_element_coverage, 1.0)
        self.assertEqual(metrics.source_reference_coverage, 1.0)
        self.assertEqual(metrics.unsupported_claim_count, 1)
        self.assertIn("temporal/change failure", metrics.baseline_failure_categories)
        self.assertGreater(metrics.baseline_output_size, 0)


if __name__ == "__main__":
    unittest.main()
