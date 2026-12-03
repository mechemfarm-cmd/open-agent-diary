# Machine plane — chain and checkpoint integration with the rebuilt store

**Status: §3.1-3.3 implemented on `feature/machine-plane-core`; not deployed, and not yet
run against the live store.** §3.4 and §3.5 remain design. The live evidence store has
been read only through a copy, and is unchanged.

---

## 0. Correction to the previous revision

An earlier revision of this document (`e736a80`) described the chain and checkpoint design
as unbuilt, and proposed it from scratch. **That was wrong.** Both modules already exist,
are tested, and have been in `main` since 2026-11-12:

| Commit | Date | What |
| --- | --- | --- |
| `39c22ee` | 2026-11-12 15:11 | hash chain, with the limit of it made explicit |
| `b63dcc1` | 2026-11-12 15:30 | off-box checkpoints, and the kill switch as a model |
| `c24cea3` | 2026-11-12 | the view, ranked rather than counted |
| `0fbb564` | 2026-11-12 16:31 | close the four implementation-review blockers |
| `3cbf14a` | — | core approved by Alice |

I did not check the package before writing, and produced a design proposal for work that was
already done — including the honest-boundary and trust-domain reasoning, which the existing
code states more precisely than my draft did. This revision replaces it and is scoped to
what is actually missing.

## 1. What already exists — do not rebuild

**`chain.py` (318 lines).** `IntegrityStatus`, `ChainLink`, `compute_hash`, `Checkpoint`,
`VerifyResult`, `HashChain` (`append` / `seal` / `save` / `load` / `checkpoint`), `verify`,
`build`. It stores **event ids, not event bodies**, which is correct: an event id is
content-derived, so altering an event changes its id and breaks the chain. The module keeps
two capabilities apart on purpose — `verify(chain)` answers *"have surviving links been
altered?"*, and `verify(chain, checkpoint=...)` answers *"has anything been removed, or the
log rolled back?"* — and the tests pin that a truncated chain passes the first and fails the
second, so nobody mistakes one for the other.

**`checkpoints.py` (233 lines).** `TrustDomain` (`UNKNOWN` by default, deliberately not
`SEPARATE_HOST`), `CheckpointSink`, `MemoryCheckpointSink`, `JsonlCheckpointSink`,
`PublishedCheckpoint` (`off_box`), `IntegrityAssessment` (`evidence`), `publish`, `assess`.
It refuses to describe a same-host checkpoint as evidence **as a property of the code**,
not as a note in a document.

**Tests:** `test_chain.py` (253 lines), `test_checkpoints.py` (164), plus chain and
checkpoint coverage in `test_review_regressions.py`. 401 passing on this branch.

The questions my earlier draft raised about the honest boundary and the off-box decision are
already answered in code. Nothing in §1 needs writing again.

## 2. What genuinely does not exist

1. **No signing.** A checkpoint is `{length, head_hash, taken_at}` — nothing more. A search
   for `sign`, `ed25519` or `hmac` across both modules returns nothing. So a checkpoint is
   only as trustworthy as the sink it lands in: anyone who can write the sink can forge one.
   For a same-host sink that hardly matters, because it proves nothing anyway — but it
   matters the moment the sink is off-box, which is the only case where a checkpoint is
   worth anything at all.
2. **No wiring to the live store.** `build()` is called in exactly one place outside the
   tests: a demonstration in `cli.py`, over in-memory events. Nothing reads
   `store/events.ndjson` and builds a chain over it. The mechanism exists; the connection to
   real data does not.
3. **No awareness of the partition.** Neither module has any notion of evidence, control or
   legacy. Both predate the rebuild by three weeks, so this is expected — but it means
   "which store gets chained" is currently undefined.
4. **No genesis.** The 2,522 certified records have never been chained.

## 3. The work

### 3.1 Chain the evidence store, and only it

`store/events.ndjson` is chained. The legacy store is not: those 523,161 records are real
observations that cannot be attributed to a capture mode, and chaining them would imply a
standing the partition deliberately withholds. The control store is empty and is not chained.

The chain must stay outside the record bytes. The rebuild certified raw payload preservation,
so adding a chain field to a record would invalidate the property just proved. `chain.py`
already stores event ids rather than bodies, which satisfies this — the integration must not
undo it.

### 3.2 Genesis, and what it honestly attests

Chaining the existing 2,522 records freezes the certified baseline. It does **not** attest to
how those records came to be; that information is gone. What it attests is that the bytes
present at genesis were exactly these bytes, in this order, and have not changed since. A
`genesis` marker records when it happened, and no presentation of the chain may describe
this as "chained from capture".

### 3.3 Signing

The real gap. A checkpoint that anyone with write access to the sink can forge is not
evidence. `assess()` already refuses to call a same-host checkpoint evidence, but it has no
way to tell a genuine off-box checkpoint from a forged one.

- Ed25519 over the canonical checkpoint bytes.
- Private key `0600`, owned by the account that owns the chain, not readable by the agent
  account. Same permission-boundary reasoning as the recorder, and void under root (§1.3).
- Verification from the public key alone. A verifier must not need to trust the machine that
  produced the checkpoint.
- Unsigned checkpoints continue to behave as they do today, and continue to be described as
  not-evidence. Signing is what changes the description, not the transport.

### 3.4 Retention made visible to the chain

Retention is an open question in the main design (§17) and this stage does not settle it.
What it must do is make retention visible, because a chain that silently loses records is
indistinguishable from one that was tampered with.

- every rotation writes a chain entry recording the boundary and the reason;
- a checkpoint is taken at the boundary, so the removed range is covered by a statement that
  predates its removal;
- the verifier distinguishes *"removed under a stated policy, covered by checkpoint N"* from
  *"missing with no explanation"*. The first is a policy outcome; the second is a finding.

### 3.5 Restore refusal

Restoring an old store with its old chain produces a state that is internally consistent and
historically false. `verify(chain, checkpoint=...)` already detects the rollback; the
integration must **refuse** rather than report and continue:

- a restored chain head predating a published checkpoint → refuse;
- a checkpoint covering a sequence the store does not contain → refuse;
- an operator override is explicit, recorded, and is itself a chain entry.

## 4. Failure modes that void a run

Following the existing convention — a failed precondition voids the run rather than
triggering an improvised recovery:

- chain verification failure;
- checkpoint signature failure;
- a sequence gap with no explanatory entry;
- a missing checkpoint where cadence requires one;
- a restore conflicting with a published checkpoint;
- the signing key readable by the agent account.

Any of these means the store is not evidence, and the honest output is that statement plus
the specifics — never a repaired chain.

## 5. Deliberately not in this stage

- No UI or viewer (`view.py` already exists).
- No alerting; whether a confirmed mismatch ever raises an alarm is an open question (§17).
- No kill switch (`killswitch.py` already exists).
- No chaining of the legacy store.
- No retention policy — only the requirement that retention be visible to the chain.

## 6. Staging and approvals

1. **This proposal** — review, and a decision on the off-box sink (§3.3).
2. **Implementation** on a branch, with tests. Nothing deployed.
3. **Dry-run verification** against the real store, read-only: genesis, chain build,
   signature verification from the public key alone, and every refusal path.
4. **Separate bounded approval** for deployment and the first live genesis, with a window —
   exactly as the evidence rebuild required.

Deployment is the gate. Code and tests are reversible; a live genesis against the certified
baseline is not.

## 7. Open questions for review

1. **Off-box sink.** The existing `JsonlCheckpointSink` is transport-agnostic. Which host
   receives checkpoints, and is its trust domain honestly `SEPARATE_HOST`?
2. **Genesis.** Chain the existing 2,522 records with the limitation stated, or begin with
   new records only?
3. **Key custody.** Which account owns the signing key, and is its isolation from the agent
   account demonstrated rather than asserted?
4. **Cadence.** Interval and count thresholds.
5. **Retention interaction.** Is "retention removes records, checkpoint covers the range"
   sufficient, or must retention freeze until the view can display it honestly?
6. **Verifier independence.** Should the verifier live on the checkpoint host rather than
   the monitored machine, so a compromised machine cannot report its own good health?

---

## 8. Implementation record

| Item | Commit | State |
| --- | --- | --- |
| §3.3 signing | `2779cca` | implemented, 19 tests |
| §3.1 evidence only + §3.2 genesis | `d472d17` | implemented |
| false-truncation fix | `97c8c59` | implemented, regression tested |
| §3.4 retention visibility | — | design only |
| §3.5 restore refusal | — | partial: `compare()` detects truncation and modification |

**Two defects were found by writing the tests and the dry run, not by reading the code:**

1. The first `verify_store()` built the chain from the store and verified it against
   itself. That passes for any well-formed store, including a rewritten, reordered or
   trimmed one — a function reporting health it had not established. It now refuses
   without a previously recorded chain or a checkpoint.
2. A checkpoint taken from a genesis-bearing chain records 2,523 links. Rebuilding without
   genesis produced 2,522 and reported `TRUNCATED` on an intact store. A false alarm on
   good data is worse than no check: it trains the operator to ignore it.

**Read-only dry run against a copy of the real store:**

```
links        2,523  (1 genesis + 2,522 records)
built in     0.09s
head hash    f07f5e1e245c39bfcd103b2e6b2744f4...
checkpoint   length=2,523

internal integrity    ok
vs its checkpoint     ok
vs a recorded copy    ok

after deleting ONE real record from the copy:
  internal integrity  ok          <- proves nothing, by design
  vs its checkpoint   truncated
  vs a recorded copy  truncated
```

The original store was read only through a copy: same size, same mtime, same SHA-256
`2b094189d567...` as certified on 2026-11-30.

*Not deployed. No genesis has been written against the live store. §3.4 and §3.5 remain
design, and the six questions in §7 are still open.*
