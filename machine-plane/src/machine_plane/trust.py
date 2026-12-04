"""What the system is allowed to say about itself.

Three claims, in ascending order of strength, and the product must always be able to state
which one it is making:

- **OBSERVABILITY** — a local chain exists, and nothing outside this machine has a record of
  it. Tampering with surviving links is detectable; deletion and rollback are not.
- **NOTARIZED** — an independent host recorded and signed this host's checkpoint claim. The
  history is now protected from local deletion or rollback, and there is an independent
  timestamp. The host did **not** verify that the checkpoint corresponds to the evidence
  chain, because it never looked at the chain.
- **AUDIT** — the checkpoint host verified enough chain material to establish that
  correspondence itself. This mode is not implemented, and this module refuses to report it.

The refusal is the point. Every failure mode this project has had to design against was a
system saying something slightly stronger than what it had established. A caller that asks
for AUDIT gets an error naming the missing capability, not a downgrade and not a banner with
a weaker adjective buried in it.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class Claim(str, Enum):
    OBSERVABILITY = "observability"
    NOTARIZED = "notarized"
    AUDIT = "audit"


class ClaimNotAvailable(RuntimeError):
    """Raised when a mode is requested that has not been implemented.

    Deliberately an exception rather than a fallback: silently returning the next-weakest
    claim is how a system ends up described as something it is not.
    """


LOCAL_ONLY_REASON = "no independent checkpoint sink configured"

NOTARIZED_MEANING = (
    "an independent host recorded and signed the monitored host's checkpoint claim"
)
NOTARIZED_LIMITATION = (
    "the checkpoint host did not independently verify the full evidence chain"
)

AUDIT_LIMITATION = (
    "independent chain verification at the checkpoint host is not implemented"
)


def state_for(*, sink_configured: bool, checkpoint_accepted: bool) -> "IntegrityState":
    """The claim this deployment can honestly make right now.

    ``sink_configured`` but not ``checkpoint_accepted`` is a normal state — the checkpoint
    host may be asleep or unreachable — and it reports observability, not notarization. A
    configured sink that has accepted nothing has protected nothing.
    """
    if sink_configured and checkpoint_accepted:
        return IntegrityState(
            claim=Claim.NOTARIZED,
            meaning=NOTARIZED_MEANING,
            limitation=NOTARIZED_LIMITATION,
        )
    if sink_configured:
        return IntegrityState(
            claim=Claim.OBSERVABILITY,
            reason="checkpoint host configured but has not accepted a checkpoint yet",
        )
    return IntegrityState(claim=Claim.OBSERVABILITY, reason=LOCAL_ONLY_REASON)


@dataclass(frozen=True)
class IntegrityState:
    """The system's self-description, with the reason it is that and no more."""

    claim: Claim
    reason: str | None = None
    meaning: str | None = None
    limitation: str | None = None

    @property
    def is_evidence(self) -> bool:
        """Only a claim stronger than observability may be called evidence."""
        return self.claim is not Claim.OBSERVABILITY

    def banner(self) -> str:
        """The exact lines the product shows. Stable, so it can be asserted in tests."""
        if self.claim is Claim.OBSERVABILITY:
            return f"Integrity: OBSERVABILITY ONLY\nReason: {self.reason}"
        if self.claim is Claim.NOTARIZED:
            return (
                "Integrity: OFF-BOX NOTARIZED\n"
                f"Meaning: {self.meaning}\n"
                f"Limitation: {self.limitation}"
            )
        raise ClaimNotAvailable(
            f"cannot report {self.claim.value}: {AUDIT_LIMITATION}"
        )


def audit_state() -> IntegrityState:
    """Refuse rather than approximate.

    Exists so that a caller reaching for audit mode gets a named failure at the point of
    use, instead of quietly receiving notarization and shipping it under the wrong word.
    """
    raise ClaimNotAvailable(
        "independent audit verification is not implemented: "
        f"{AUDIT_LIMITATION}. Use notarization and describe it as such."
    )