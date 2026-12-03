# Machine plane — chain and checkpoints

**Status: proposal. Nothing here is implemented, deployed, or executed.** No code in this
document runs against the live store. The evidence baseline rebuilt on 2026-11-30 is
read-only input to this design, not a target of it.

Numbering note: §16 of `machine-plane.md` calls this *Stage 3*. The recorder deployment
took that number in practice, so this document calls it **Stage 4** to avoid ambiguity.
The dependency is what matters: the chain cannot be built until the store is trustworthy,
which is why Alice froze it behind the overwrite fix and the evidence rebuild. Both landed.

---

## 1. What this is, in plain language

Right now the evidence store is a file. Every record in it is backed by a surviving
artifact, and we can prove that *today*, by re-deriving it. What we cannot do is prove it
tomorrow, or prove that nothing was quietly removed in between.

A chain fixes the first half of that. Each record gets folded into a running value, so that
changing or removing any record breaks every value after it. You cannot edit history
without leaving a mark.

Checkpoints fix the other half. A chain on its own protects the records that are still
there — it says nothing about records that were deleted wholesale, because a shorter chain
is still a perfectly valid chain. A checkpoint is a signed statement, sent off the machine,
saying *the chain reached this value at this point*. Once that statement is somewhere the
machine cannot reach, deleting records stops being invisible.

## 2. The honest boundary

This section exists because the project's own rule (§1.2) says that if we use the words
*evidence*, *integrity* or *flight recorder*, off-box checkpoints are required rather than
optional. So, stated before anything is built:

**A chain with checkpoints proves:**

- the records present are mutually consistent and unaltered since they were chained;
- no record was modified, reordered, inserted or removed without the chain head changing;
- the chain reached a stated value at a stated time, and that statement was not made by
  the machine after the fact.

**It does not prove:**

- that no *earlier* segment was deleted — unless a checkpoint exists that covers it;
- that the disk was not rolled back to a consistent earlier state;
- anything at all about records that predate genesis (§5);
- anything, if the agent holds root. That was already outside the guarantee (§1.3) and
  the chain does not change it.

**And the naming consequence, which is a decision rather than a detail:** if checkpoints
never leave the machine, the honest name for this system stays *observability with loss
reporting*. It becomes audit only when a checkpoint is somewhere the machine cannot reach.
§7 is therefore the section that decides what this stage actually is.

## 3. What gets chained, and where the chain lives

**Chained:** the evidence store — `store/events.ndjson`. Those are the records the system
is willing to call evidence.

**Not chained in this stage:** the legacy store. Those 523,161 records are real
observations that cannot be attributed to a capture mode, so they are kept but not
presented as evidence. Chaining them would imply a standing the partition deliberately
withholds. If we later want them covered, that is a separate decision with its own
justification.

**The chain lives outside the records.** This is a hard constraint, not a preference. The
rebuild's verification established raw payload preservation: the bytes of each record are
certified to match the source. Adding a chain field to a record would change those bytes
and invalidate the property we just proved. So the chain is a separate append-only log:

```
store/chain/chain.ndjson
  {"seq": 1, "record_key": "...", "record_sha256": "...", "h": "..."}
  {"seq": 2, "record_key": "...", "record_sha256": "...", "h": "..."}
```

with

```
h_i = SHA-256( h_{i-1} ‖ record_key_i ‖ record_sha256_i )
```

Storing `record_sha256` means verification does not need to re-read the artifact tree, and
`record_key` ties each link to a specific record rather than a position. Sequence numbers
come from the ingestion-time logical sequence (§10), not from timestamps.

## 4. Genesis, and what it honestly attests

The evidence store already holds 2,522 records. They were not chained when they were
written — the chain did not exist. So there are two options:

**(a) Genesis at the current head.** Chain the existing records now, and record a `genesis`
entry naming the moment it happened.

**(b) Chain only new records**, leaving the existing 2,522 outside the chain entirely.

Recommendation: **(a), with the limitation stated wherever the chain is presented.** A
genesis chain does not attest to how those records came to be — it cannot, the information
is gone. What it does attest is that *the bytes present at genesis were exactly these
bytes, in this order, and have not changed since*. That is a real and useful property: it
freezes the baseline we just certified, and it means any later alteration is detectable.
It is simply not the same claim as "chained from the moment of capture", and it must never
be described as if it were.

This is the same distinction the project already makes between evidence and legacy. A
narrow true claim beats a broad one that quietly overstates.

## 5. Checkpoints

A checkpoint is a signed statement about the chain at a moment in time:

```
{
  "at_seq": 2522,
  "count": 2522,
  "chain_head": "...",
  "created": "2026-12-...T..:..:..Z",
  "recorder_id": "...",
  "schema": 1,
  "signature": "..."
}
```

- **Cadence.** On a fixed interval and on a fixed count of new records, whichever comes
  first — plus one at every rotation and at every clean shutdown. The exact numbers are
  a tuning decision (§10).
- **Signature.** Ed25519. The private key is held with `0600` by the account that owns the
  chain, and is not readable by the agent account. This is the same reasoning as the
  recorder's isolation: it is a permission boundary, and like all of them here it is void
  if the agent has root.
- **Verification is separate from creation.** A verifier needs only the public key and the
  checkpoint files. It must not need to trust the machine that produced them.

## 6. Off-box — the decision this stage turns on

A checkpoint that stays on the machine proves nothing about that machine, because whoever
can edit the store can edit the checkpoints too. For the chain to mean what §1.2 says it
must mean, checkpoints have to land somewhere else.

Options, with honest costs:

| Option | Protects against | Cost |
| --- | --- | --- |
| Another host on the LAN, append-only | local deletion, rollback | a second machine must be reachable and trusted |
| Off-site (a mailbox, an object store) | the above, plus fire/theft | an outbound path and a third party |
| Removable media, rotated | the above, air-gapped | someone must physically move it |
| Nowhere | nothing | the system is not audit and must not be called that |

**Recommendation: another host on the LAN, with the honest caveat stated.** The fleet
already has machines that are usually up (lucy, david), and the threat model's primary
concern is an unprivileged agent on the monitored machine — not an attacker with physical
access to the whole house. That makes LAN delivery a real improvement over local-only at
low cost. It is not the strongest option, and the documentation should say which threats
it does and does not cover rather than implying the strongest.

**This is the main question for review.** It is a decision about what the guarantee is
worth, and it should be made deliberately rather than defaulted.

## 7. Crash, torn tails, and recovery

The recorder already seals a torn segment with a terminal marker and refuses to overwrite
(§10, and `34b123f`). The chain inherits the same discipline:

- a chain tail may be partial; on restart it is sealed with a terminal marker;
- recovery truncates to the **last verified link**, never to the last line present;
- the truncation is recorded as a gap, not silently absorbed;
- a chain entry that cannot be verified stops recovery and is reported, rather than being
  skipped to reach a consistent-looking state.

The failure direction is deliberate: an unexplained chain break is a finding, not an
inconvenience. Silently repairing it would destroy the property the chain exists to
provide.

## 8. Retention and rotation

Retention is an open question in the main design (§17) and this stage cannot settle it.
What this stage must do is make retention *visible to the chain*, because a chain that
silently loses records is indistinguishable from one that was tampered with.

- every rotation writes a chain entry recording the boundary and the reason;
- a checkpoint is taken at the boundary, so the removed range is covered by a statement
  that predates its removal;
- the verifier distinguishes "records removed under a stated retention policy, covered by
  checkpoint N" from "records missing with no explanation". The first is a policy outcome;
  the second is a finding.

Without this, retention and tampering look identical from the outside — which would make
the chain useless precisely when it matters.

## 9. Backup and restore

Restoring an old store together with its old chain produces a state that is internally
consistent and historically false. The defence is the checkpoint: a restore that conflicts
with a checkpoint the machine has already published must **fail closed**.

- if the restored chain head predates a known checkpoint, refuse and report;
- if a checkpoint exists for a sequence the restored store does not contain, refuse;
- the operator can override deliberately and explicitly, and the override is itself
  recorded as a chain entry.

This is the same shape as the evidence rebuild's refusal rules: the system states what it
knows and refuses to guess.

## 10. Failure modes that void a run

Following the existing convention — a failed precondition voids the run rather than
triggering an improvised recovery:

- chain verification failure;
- checkpoint signature failure;
- a sequence gap with no explanatory entry;
- a missing checkpoint where one is required by cadence;
- a restore that conflicts with a published checkpoint;
- the signing key being readable by the agent account.

Any of these means the store is not evidence, and the honest output is that statement plus
the specifics — never a repaired chain.

## 11. Deliberately not in this stage

- No UI, no viewer, no ranked exceptions. That is the later view stage.
- No alerting. A confirmed mismatch is recorded and ranked; whether it ever raises an alarm
  is an open question in §17 and is not settled here.
- No kill switch.
- No chaining of the legacy store.
- No retention policy — only the requirement that retention be visible to the chain.

## 12. Staging and approvals

1. **This proposal** — review and decision, particularly §6.
2. **Implementation** on a branch, with tests, nothing deployed.
3. **Dry-run verification** against the real store, read-only: genesis, chain build,
   checkpoint creation, verification from the public key alone, and the refusal paths.
4. **Separate bounded approval** for deployment and the first live genesis, with a window,
   exactly as the evidence rebuild required.

Deployment is the gate. Code and tests are reversible; a live genesis against the certified
baseline is not, and it will not happen on the strength of this document.

## 13. Open questions for review

1. **Off-box destination (§6).** LAN host, off-site, removable media, or accept that this
   is observability rather than audit? This determines what the system may be called.
2. **Genesis (§4).** Is chaining the existing 2,522 records acceptable with the limitation
   stated, or should the chain begin only with new records?
3. **Key custody.** Which account owns the signing key, and is its isolation from the agent
   account demonstrated rather than asserted?
4. **Cadence.** Interval and count thresholds for checkpoints.
5. **Rotation interaction (§8).** Is "retention removes records, checkpoint covers the
   range" sufficient, or does retention need to be frozen until the view stage can display
   it honestly?
6. **Verifier independence.** Should the verifier live on the checkpoint host rather than
   the monitored machine, so that a compromised machine cannot report its own good health?

---

*Proposal only. No implementation exists, nothing has been deployed, and the live evidence
store has not been opened for write. The 2,522-record baseline remains exactly as certified
on 2026-11-30.*
