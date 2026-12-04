#!/usr/bin/env python3
"""Submit the first production checkpoint: genesis plus the evidence chain.

This is the one operation that writes production checkpoint history, so it is a reviewed
script rather than a sequence typed at a terminal. It refuses rather than improvising, and
`--check` runs every precondition and exits without submitting — which is what should be run
before the window opens, not during it.

What it does, in order:

1. confirm the production checkpoint store is empty (no prior submission);
2. recompute the genesis hash from the declared origin and require it to equal the configured
   value — a mismatch refuses and never updates the receiver's configuration;
3. build the chain from the snapshot: the genesis link plus every evidence record;
4. submit it as the first production checkpoint;
5. verify the receipt from public material alone;
6. report OFF-BOX NOTARIZED, never audit.

A `Pending` outcome means the checkpoint host was unreachable. That is a reschedule, not a
retry: the honest result of the window is that no checkpoint was produced. The script says so
and exits non-zero rather than looping.
"""

from __future__ import annotations

import argparse
import os
import stat
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from machine_plane.chain import GENESIS, compute_hash  # noqa: E402
from machine_plane.chain_store import build_from_store  # noqa: E402
from machine_plane.sink import Pending, Receipt, Rejected, verify_receipt  # noqa: E402
from machine_plane.submitter import CheckpointSubmitter  # noqa: E402
from machine_plane.transport import (  # noqa: E402
    SshCheckpointSink,
    check_identity_file,
    restricted_ssh_command,
)
from machine_plane.trust import Claim, state_for  # noqa: E402

CHAIN_ID = "emily-evidence"
DECLARED_ORIGIN = "2026-12-04T00:00:00Z"
DECLARED_GENESIS = "27675f09315cdfcf58a8bab262896df2a764d0c4c037c389ced43baff97a9d5a"
EXPECTED_RECORDS = 2522
KEY_ID = "04f24418710d39b2"

SUBMISSION_KEY = Path.home() / ".ssh" / "id_ed25519_checkpoint"
STATE_FILE = Path.home() / ".machine-plane" / "submitter-state.json"
REMOTE = {
    "user": "willardmechem",
    "host": "100.90.150.39",
    "command": (
        "/Users/willardmechem/machine-plane/.venv/bin/python -m machine_plane.transport "
        "serve /Users/willardmechem/.machine-plane/checkpoint-key "
        f"{CHAIN_ID} {DECLARED_GENESIS} "
        "/Users/willardmechem/.machine-plane/checkpoints.ndjson"
    ),
}


def declared_genesis_hash() -> str:
    import datetime

    instant = datetime.datetime.strptime(
        DECLARED_ORIGIN, "%Y-%m-%dT%H:%M:%SZ"
    ).replace(tzinfo=datetime.timezone.utc)
    return compute_hash(0, GENESIS, instant.timestamp(), "")


def production_store_is_clean() -> tuple[bool, str]:
    """Ask the checkpoint host whether it has accepted anything yet.

    Read through the ordinary admin session, not the submission credential: the submission
    credential is write-only by design and cannot list anything, which is the point.
    """
    probe = subprocess.run(
        ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", "mac",
         "test -f ~/.machine-plane/checkpoints.ndjson && "
         "wc -l < ~/.machine-plane/checkpoints.ndjson || echo 0"],
        capture_output=True, text=True, check=False, timeout=60,
    )
    if probe.returncode != 0:
        return False, f"cannot reach the checkpoint host: {probe.stderr.strip()[:120]}"
    count = probe.stdout.strip().splitlines()[-1] if probe.stdout.strip() else "0"
    if count != "0":
        return False, f"the production checkpoint store already holds {count} entry(ies)"
    return True, "production checkpoint store is empty"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", required=True,
                        help="readable copy of store/events.ndjson")
    parser.add_argument("--check", action="store_true",
                        help="run every precondition and exit without submitting")
    args = parser.parse_args()

    snapshot = Path(args.snapshot)
    print("genesis submission — preconditions")
    print(f"  chain id          {CHAIN_ID}")
    print(f"  declared origin   {DECLARED_ORIGIN}")

    # 1. genesis hash must match the configured value. A mismatch refuses.
    recomputed = declared_genesis_hash()
    print(f"  recomputed genesis {recomputed}")
    if recomputed != DECLARED_GENESIS:
        print("  REFUSED: the recomputed genesis hash does not match the configured value.")
        print("  The receiver configuration is NOT updated. Investigate before proceeding.")
        return 2
    print("  genesis matches the configured value")

    # 2. the production checkpoint store must be empty.
    clean, why = production_store_is_clean()
    print(f"  checkpoint store  {why}")
    if not clean:
        # Report the actual reason. Saying "requires empty history" when the host was
        # simply unreachable would send someone looking at the wrong thing.
        print(f"  REFUSED: {why}")
        return 2

    # 3. the chain must build, and hold exactly the expected records plus genesis.
    if not snapshot.is_file():
        print(f"  REFUSED: no snapshot at {snapshot}")
        return 2
    import datetime

    instant = datetime.datetime.strptime(
        DECLARED_ORIGIN, "%Y-%m-%dT%H:%M:%SZ"
    ).replace(tzinfo=datetime.timezone.utc).timestamp()
    chain = build_from_store(snapshot.parent, genesis_at=instant)
    records = len(chain) - 1
    print(f"  chain             {len(chain):,} links ({records:,} records + genesis)")
    if records != EXPECTED_RECORDS:
        print(f"  REFUSED: expected {EXPECTED_RECORDS:,} records, found {records:,}")
        return 2

    # The credential is a precondition: check it in --check mode too, so the window never
    # discovers an unusable key at the moment it matters.
    try:
        check_identity_file(SUBMISSION_KEY)
        print(f"  submission key    {SUBMISSION_KEY} (present, owner-only)")
    except (FileNotFoundError, PermissionError) as exc:
        print(f"  REFUSED: {exc}")
        return 2

    if args.check:
        print("\nall preconditions hold; nothing submitted (--check)")
        return 0

    # 4. submit.
    # The dedicated write-only credential, named explicitly. Relying on ssh's default
    # identity could select a different authorized_keys entry or a shell-capable account,
    # which would void the credential boundary this deployment exists to establish.
    try:
        check_identity_file(SUBMISSION_KEY)
    except (FileNotFoundError, PermissionError) as exc:
        print(f"  REFUSED: {exc}")
        return 2
    sink = SshCheckpointSink(
        restricted_ssh_command(
            user=REMOTE["user"],
            host=REMOTE["host"],
            remote_command=REMOTE["command"],
            identity_file=SUBMISSION_KEY,
        ),
        timeout=60,
    )
    submitter = CheckpointSubmitter(
        sink, chain_id=CHAIN_ID, genesis_hash=DECLARED_GENESIS,
        key_id=KEY_ID, state_file=STATE_FILE,
    )
    outcome = submitter.submit(chain, submitted_at=time.time())

    if isinstance(outcome, Pending):
        print(f"\nPENDING: {outcome.reason}")
        print("The checkpoint host was unreachable. No checkpoint was produced.")
        print("This is a RESCHEDULE, not a retry. Do not loop.")
        return 3
    if isinstance(outcome, Rejected):
        print(f"\nREJECTED by rule {outcome.rule!r}: {outcome.detail}")
        print("Stop and investigate. Do not retry blindly.")
        return 4
    if not isinstance(outcome, Receipt):
        print(f"\nunexpected outcome: {outcome!r}")
        return 5

    # 5. verify from public material alone.
    verified = verify_receipt(outcome)
    print(f"\nreceipt           length={outcome.length:,} key={outcome.key_id}")
    print(f"  received_at     {outcome.received_at:.0f} (checkpoint host clock)")
    print(f"  signature       {outcome.signature[:32]}...")
    print(f"  verifies        {verified}")
    if not verified:
        print("  the receipt does not verify; treat the submission as failed")
        return 6

    # 6. the words.
    state = state_for(sink_configured=True, checkpoint_accepted=True)
    print()
    for line in state.banner().splitlines():
        print(f"  {line}")
    if state.claim is not Claim.NOTARIZED:
        print("  unexpected claim; refusing to report")
        return 7
    print("\ngenesis checkpoint submitted and verified")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())