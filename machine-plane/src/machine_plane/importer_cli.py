"""``machine-plane-import`` — unprivileged ingestion of sealed segments.

Gate 2 is a **mandatory precondition here, not a report**. A segment is scanned
before it is imported; a segment that fails is refused and recorded as refused,
and never ingested as ordinary machine evidence. A detector an operator can run
after the fact is not a boundary.

Unprivileged by design: it reads segments through the ``mp-read`` group and cannot
write, truncate or delete anything in the spool. It writes only its own store.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

from .importer import Importer
from .privacy_gate import run_gate
from .accounting import Counts
from .privacy_scan import account_segment, gate2
from .spool import Spool, SpoolError

DEFAULT_PROBES = Path("/usr/lib/machine-plane/probes")


class FileStore:
    """Append-only JSONL store, with record-key deduplication."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._keys: set[str] = set()
        if self.path.exists():
            for line in self.path.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                try:
                    self._keys.add(json.loads(line)["record_key"])
                except (ValueError, KeyError):
                    continue

    def has(self, record_key: str) -> bool:
        return record_key in self._keys

    def append(self, record: dict) -> None:
        descriptor = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            os.write(descriptor, (json.dumps(record, sort_keys=True) + "\n").encode("utf-8"))
        finally:
            os.close(descriptor)
        self._keys.add(record["record_key"])


def _producer_module() -> Path:
    import machine_plane

    return Path(machine_plane.__file__).parent / "producers" / "linux_ebpf.py"


#: Where each import mode reads and writes. One definition, because the rebuild's
#: destination plan has to match this exactly — a migration that installs to a path
#: nothing consumes reports success while changing nothing.
STORE_ROOT = Path("/var/lib/machine-plane/store")


def default_store_path(*, control: bool = False, legacy: bool = False) -> Path:
    if control and legacy:
        raise ValueError("control and legacy are different stores")
    if control:
        return STORE_ROOT / "control" / "events.ndjson"
    if legacy:
        return STORE_ROOT / "legacy" / "events.ndjson"
    # Evidence keeps the top-level path: the importer already reads it and the live file
    # is already there.
    return STORE_ROOT / "events.ndjson"


def _refuse(refused_dir: Path, segment: Path, scan) -> Path:
    """Record a refusal next to the store, where the importer may write."""
    refused_dir.mkdir(parents=True, exist_ok=True)
    target = refused_dir / f"{segment.name}.refused.json"
    target.write_text(
        json.dumps(
            {
                "segment": segment.name,
                "size": segment.stat().st_size,
                "refused_at": time.time(),
                "findings": [str(finding) for finding in scan.findings],
            },
            indent=2,
            sort_keys=True,
        ),
        encoding="utf-8",
    )
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="machine-plane-import")
    parser.add_argument("--spool", default="/var/lib/machine-plane/spool")
    parser.add_argument("--store", default=None)
    parser.add_argument("--checkpoint-dir", default="/var/lib/machine-plane/store/checkpoints")
    parser.add_argument("--refused-dir", default="/var/lib/machine-plane/store/refused")
    parser.add_argument("--probes", default=str(DEFAULT_PROBES))
    parser.add_argument("--scope", default=None, help="scope whose events count as attributable")
    parser.add_argument("--recorder", default="machine-plane-recorder")
    parser.add_argument(
        "--legacy",
        action="store_true",
        help="import segments with no recorded capture mode into the legacy store; "
        "they are not workload evidence and never enter the evidence store",
    )
    parser.add_argument(
        "--control",
        action="store_true",
        help="import control-run segments into the control store; never the "
        "workload-evidence store",
    )
    args = parser.parse_args(argv)
    if args.control and args.legacy:
        parser.error("--control and --legacy are different stores; pick one")
    if args.store is None:
        args.store = str(default_store_path(control=args.control, legacy=args.legacy))
    if args.control and args.recorder:
        pass  # control runs still use the same recorder id; the mode separates them

    spool_dir = Path(args.spool)
    store = FileStore(Path(args.store))
    checkpoints = Path(args.checkpoint_dir)
    checkpoints.mkdir(parents=True, exist_ok=True)

    # Gate 1 first: without a known field set, Gate 2 cannot tell an undefined
    # field from a legitimate one. No probes means no schema, which means no
    # import — failing closed rather than importing on an assumed schema.
    probe_paths = sorted(Path(args.probes).glob("*.bt"))
    gate1 = run_gate(
        probe_paths,
        producer_module=_producer_module(),
        mode="control" if args.control else "filtered",
    )
    print(gate1.report())
    if not gate1.passed:
        print("\nrefusing to import: Gate 1 failed, so no schema is trustworthy",
              file=sys.stderr)
        return 1

    segments = sorted(spool_dir.glob("segment-*.ndjson"))
    if not segments:
        print("no sealed segments to import")
        return 0

    totals = Counts(scope_requested=args.scope is not None)
    segment_scopes: set[str] = set()
    imported_total = duplicates_total = refused_records = already_total = 0
    refused: list[str] = []
    mode_skipped: list[str] = []

    def accumulate(total: Counts, part: Counts) -> None:
        total.lifecycle += part.lifecycle
        total.action += part.action
        total.gaps += part.gaps
        total.unreadable += part.unreadable
        total.in_scope_actions += part.in_scope_actions
        total.out_of_scope_actions += part.out_of_scope_actions
        total.unmatched_actions += part.unmatched_actions

    for segment in segments:
        checkpoint = checkpoints / f"{segment.name}.offset"
        offset = 0
        if checkpoint.exists():
            try:
                offset = int(json.loads(checkpoint.read_text()).get("offset", 0))
            except ValueError:
                offset = 0

        try:
            counts, _events, already = account_segment(
                segment,
                recorder_id=args.recorder,
                checkpoint_offset=offset,
                expected_scope=args.scope,
            )
        except ValueError as error:
            print(f"  FAILED {segment.name}: {error}", file=sys.stderr)
            return 1

        # Modes do not mix, in either direction. A control segment counted as
        # workload evidence overstates what the workload did; a filtered segment in
        # the control store would make the comparison meaningless.
        # Skip, do not abort. One segment of the wrong mode is a reason to refuse
        # that segment; it is not a reason to leave every later segment unimported.
        # Returning here meant a stale control artifact in the spool silently
        # starved every capture that sorted after it.
        # A segment with no recorded mode is not filtered evidence. It predates the
        # mode field, so nobody said what it was; relabelling it would turn a
        # host-wide capture into an apparent workload measurement.
        if counts.capture_mode == "unknown" and not args.legacy:
            print(
                f"  REFUSED {segment.name}: no capture mode recorded — this predates "
                "mode provenance and cannot be read as workload evidence. Import it "
                "with --legacy into the legacy store if it must be kept.",
                file=sys.stderr,
            )
            mode_skipped.append(segment.name)
            continue
        if args.legacy and counts.capture_mode != "unknown":
            print(
                f"  REFUSED {segment.name}: has capture_mode="
                f"{counts.capture_mode}, so it is not legacy",
                file=sys.stderr,
            )
            mode_skipped.append(segment.name)
            continue
        if args.control and counts.capture_mode != "control":
            print(
                f"  REFUSED {segment.name}: not a control run "
                f"(capture_mode={counts.capture_mode})",
                file=sys.stderr,
            )
            mode_skipped.append(segment.name)
            continue
        if not args.control and counts.capture_mode == "control":
            print(
                f"  REFUSED {segment.name}: control artifact in the workload-evidence "
                "path — import it with --control",
                file=sys.stderr,
            )
            mode_skipped.append(segment.name)
            continue

        # The scan is a precondition, not a report.
        scan = gate2(segment, recorder_id=args.recorder, probe_fields=gate1.fields)
        if not scan.passed:
            path = _refuse(Path(args.refused_dir), segment, scan)
            refused.append(segment.name)
            refused_records += counts.records
            already_total += already
            accumulate(totals, counts)
            print(f"  REFUSED {segment.name} — see {path}")
            for finding in scan.findings[:5]:
                print(f"    {finding}")
            continue

        try:
            result = Importer(
                Spool(segment, args.recorder),
                recorder_id=args.recorder,
                store=store,
                checkpoint_path=checkpoint,
            ).run()
        except (SpoolError, ValueError) as error:
            print(f"  FAILED {segment.name}: {error}", file=sys.stderr)
            return 1

        if not (counts.totals_balance and counts.actions_balance):
            print(f"  ACCOUNTING MISMATCH {segment.name}", file=sys.stderr)
            for line in counts.report_lines():
                print(f"    {line}", file=sys.stderr)
            return 1

        imported_total += result.imported
        duplicates_total += result.duplicates
        already_total += already
        accumulate(totals, counts)
        if counts.scope_in_segment is not None:
            segment_scopes.add(counts.scope_in_segment)
        for line in counts.report_lines():
            print(f"  {line}")

    totals.scope_in_segment = next(iter(segment_scopes)) if len(segment_scopes) == 1 else None
    print()
    for line in totals.report_lines():
        print(line)

    ingested = imported_total + duplicates_total + refused_records + already_total
    print(
        f"ingested  : {imported_total} imported + {duplicates_total} duplicates"
        f" + {refused_records} refused + {already_total} already = {ingested}"
        f"  [{'reconciles' if ingested == totals.records else 'DOES NOT RECONCILE'}]"
    )
    print(f"store     : {store.path}")

    if args.scope is None and segment_scopes:
        print("  NOTE: no --scope given. Attribution above is relative to each segment's")
        print("        own recorded scope — the value the kernel predicate was given —")
        print("        not to a scope you chose. It says what was captured, not what ran.")

    if refused:
        print(f"\nrefused segments: {len(refused)} — not imported as evidence",
              file=sys.stderr)
    if mode_skipped:
        print(f"\nskipped for mode mismatch: {len(mode_skipped)} — left in the spool",
              file=sys.stderr)
    return 1 if (refused or mode_skipped) else 0

if __name__ == "__main__":
    sys.exit(main())
