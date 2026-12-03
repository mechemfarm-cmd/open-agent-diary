"""Chain the evidence store — the connection between the chain and real data.

``chain.py`` builds a chain over events it is handed. Until now nothing handed it real
records: the only caller outside the tests was a demonstration in ``cli.py`` over in-memory
events. This module reads ``store/events.ndjson`` and chains it.

Three properties are load-bearing here:

**Only the evidence store is chained.** The legacy store holds records that are real
observations but cannot be attributed to a capture mode. Chaining them would imply a
standing the partition deliberately withholds. Control is a separate store and is not
chained either. Asking this module for anything but evidence is a refusal, not a parameter.

**The path comes from the importer, not from here.** ``default_store_path()`` is the single
definition of where each mode reads, established during the evidence rebuild after the
destination plan and the consumer drifted apart. The chain resolves its target through that
same function, so the chain cannot end up reading a file the importer does not write. A test
pins that this module's path equals ``rebuild.live_path`` for evidence.

**Genesis is inside the chain.** Chaining the records that already existed does not attest
to how they came to be — that information is gone. It attests that the bytes present at
genesis were exactly these bytes, in this order. That limitation is only trustworthy if the
genesis moment cannot be quietly moved, so it is a link in the chain rather than a note
beside it: removing or altering it breaks every hash after it.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

from .chain import ChainLink, HashChain, IntegrityStatus, VerifyResult, verify
from .importer_cli import default_store_path

EVIDENCE = "evidence"
GENESIS_KIND = "genesis"


class ChainStoreError(RuntimeError):
    """Raised when the store cannot be chained as evidence."""


def evidence_path(store_root: Path | None = None) -> Path:
    """Where the evidence store lives, by the importer's own definition.

    ``store_root`` exists for tests and for read-only dry runs against a copy. Production
    passes nothing and gets the canonical path.
    """
    if store_root is None:
        return default_store_path()
    return Path(store_root) / "events.ndjson"


def read_records(path: Path) -> Iterator[tuple[int, dict]]:
    """Yield ``(line_number, record)`` for each non-blank line of an ndjson store."""
    with open(path, "r", encoding="utf-8") as handle:
        for number, line in enumerate(handle):
            if line.strip():
                yield number, json.loads(line)


def build_from_store(
    store_root: Path | None = None,
    *,
    genesis_at: float | None = None,
) -> HashChain:
    """Chain the evidence store, optionally recording a genesis marker first.

    Fails closed. A record that cannot be content-addressed cannot be chained, and
    skipping it would produce a chain that verifies while covering less than it claims.
    """
    path = evidence_path(store_root)
    if not path.is_file():
        raise ChainStoreError(f"no evidence store at {path}; nothing to chain")

    chain = HashChain()
    if genesis_at is not None:
        # Records when chaining began over records that already existed. Deliberately a
        # link, so it cannot be moved without breaking the chain.
        chain.append_id(event_id="", recorded_at=genesis_at, kind=GENESIS_KIND)

    for number, record in read_records(path):
        event_id = record.get("event_id")
        if not event_id:
            raise ChainStoreError(
                f"record on line {number + 1} of {path.name} has no event_id; "
                f"refusing to chain a record that cannot be content-addressed"
            )
        recorded_at = record.get("recorded_at")
        if recorded_at is None:
            recorded_at = (record.get("event") or {}).get("wall_time")
        if recorded_at is None:
            raise ChainStoreError(
                f"record on line {number + 1} of {path.name} has no time; "
                f"a link with an invented timestamp is not evidence"
            )
        chain.append_id(event_id=event_id, recorded_at=float(recorded_at))
    return chain


def compare(recorded: HashChain, rebuilt: HashChain) -> VerifyResult:
    """Check a chain rebuilt from the store against a previously recorded one.

    The recorded chain is a witness of what the store contained. The rebuilt chain must
    extend it consistently: every recorded link must still be present, unchanged, at the
    same index. Growth past the recorded length is normal and allowed — that is just new
    records arriving.
    """
    if len(rebuilt) < len(recorded):
        return VerifyResult(
            IntegrityStatus.TRUNCATED,
            len(rebuilt),
            f"recorded chain held {len(recorded)} links, the store now yields "
            f"{len(rebuilt)}",
        )
    for index, (was, now) in enumerate(zip(recorded.links, rebuilt.links)):
        if was.hash != now.hash:
            return VerifyResult(
                IntegrityStatus.MODIFIED,
                index,
                "the store no longer produces the link that was recorded at this "
                "position",
            )
    return VerifyResult(IntegrityStatus.OK)


def verify_store(
    store_root: Path | None = None,
    *,
    against: HashChain | None = None,
    checkpoint=None,
    genesis_at: float | None = None,
) -> VerifyResult:
    """Verify the store against a previously recorded chain, or against a checkpoint.

    **One of the two is required, and this is not a convenience.** A chain rebuilt from the
    store and then verified is checked against itself: it passes for any well-formed store,
    including one that has been rewritten, reordered or trimmed. Building is not verifying,
    and a function that returned OK in that case would report health it has not established
    — the exact failure this package keeps having to design against. So it refuses instead.
    """
    if against is None and checkpoint is None:
        raise ChainStoreError(
            "a chain rebuilt from the store cannot verify that store: it would be "
            "compared against itself and would always pass. Supply a previously "
            "recorded chain (against=...) or a checkpoint (checkpoint=...)."
        )
    # The rebuilt chain has to have the same shape as the witness, or the comparison
    # reports a difference that is really a disagreement about construction. Found on
    # the real store: a checkpoint taken from a genesis-bearing chain (2,523 links) was
    # checked against a chain rebuilt without genesis (2,522) and reported TRUNCATED on
    # an intact store. A check that cries wolf on good data is worse than no check.
    if genesis_at is None and against is not None:
        marker = genesis_link(against)
        if marker is not None:
            genesis_at = marker.recorded_at

    rebuilt = build_from_store(store_root, genesis_at=genesis_at)
    if against is not None:
        return compare(against, rebuilt)
    return verify(rebuilt, checkpoint=checkpoint)


def genesis_link(chain: HashChain) -> ChainLink | None:
    """The genesis marker, if this chain has one."""
    for link in chain.links:
        if link.kind == GENESIS_KIND:
            return link
    return None
