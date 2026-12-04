# Machine plane — chain and checkpoint integration with the rebuilt store

**Status: the notarization product is implemented and deployed, and the first production
genesis checkpoint is submitted and verified.** The chain is anchored at length 2,523 on
chain `emily-evidence`. It is **not audit** and must not be called that. §3.4 and §3.5 remain
design. No further chain extension, key rotation, new capture, deletion or audit claim is
authorised by the genesis approval.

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

## 6. The trust architecture: three roles, three modes

### 6.1 Roles, and no hostnames

Three roles, and the design names none of them after a machine:

| Role | Runs | Holds |
| --- | --- | --- |
| **Monitored host** | agent, recorder, evidence store, local chain | no private key, ever |
| **Checkpoint host** | receiver, append-only checkpoint history | the private Ed25519 key |
| **Verifier** | reads public key, checkpoint history, local chain | nothing secret |

No hostname appears in the design or the code. Which machine plays which role is deployment
configuration. Naming a specific machine would make the product a description of one
household's setup rather than a system.

### 6.2 The sink contract

The chain depends on a contract, not on a transport:

```
CheckpointSink
    submit(payload) -> Receipt | Pending | Rejected
```

A `Receipt` carries chain id, key id, length, head hash, submitted time, receipt time, and
the signature. `Pending` exists because an unavailable sink is a normal state, not an
exception (§6.6).

Transports are interchangeable behind that contract: a restricted SSH receiver, HTTPS with
client authentication, a write-only SFTP drop, append-only object storage, another
appliance. Restricted SSH is the first implementation because it is the smallest thing that
can be made write-only — not because it is the architecture.

### 6.3 The receiver is not a blind signing oracle

This requirement decides whether the words mean anything. A host that signs whatever the
monitored host sends can be driven by a compromised agent: submit a fabricated checkpoint,
collect a signature, and the forgery is now authenticated.

The receiver must enforce, on every submission:

- **chain id** — known, and the one this key is associated with;
- **key id** — known, and current or explicitly retired;
- **monotonic length** — never accept a checkpoint shorter than the last accepted one;
- **no conflict at an accepted position** — a different head hash at an already accepted
  length is a rejection, not an update;
- **duplicate idempotence** — an identical resubmission returns the original receipt;
- **previous-checkpoint linkage** — the payload must chain to the last accepted checkpoint,
  not merely be plausible in isolation;
- **known genesis identity** — a submission claiming a different genesis is rejected;
- **append-only storage** — nothing accepted is deleted or rewritten;
- **explicit rotation** — a new key is a recorded, versioned event;
- **durable commit** — fsync before acknowledging;
- **unavailable sink** — reported as pending, never approximated.

### 6.4 Notarized is not audit, and the naming must follow

A checkpoint signed by a host that only saw a payload the monitored host supplied is an
**off-box notarized checkpoint**. It proves the payload existed and was signed. It does not
prove the checkpoint corresponds to the evidence chain, because the host never looked at the
chain.

For the stronger claim, the checkpoint host must independently verify enough chain material
to establish that correspondence. Until it does, the product says *notarized*, not
*independent audit evidence* — the same distinction already drawn between evidence and
legacy, stated at the point of use rather than in a footnote.

### 6.5 Three supported modes

**1. Independent checkpoint mode.** Separately configured checkpoint host satisfying §6.3.
Only this mode can eventually support evidence claims, and only once §6.4 is satisfied too.

**2. Local-only mode.** One-machine users are still supported. The chain runs, and the
product reports exactly this, without softening:

```
Integrity: OBSERVABILITY ONLY
Reason: no independent checkpoint sink configured
```

It must not call local-only chain state audit evidence, and must not degrade silently into
weaker wording.

**3. User-provided external sink.** Any implementation of the contract satisfies it.

### 6.6 When the sink is unavailable

An unavailable sink is a state, not an error path. The monitored host records the checkpoint
as **pending** and reports the degradation explicitly; the description of the system drops
back to observability for that interval and returns only when a submission is actually
accepted. A sleeping laptop or a powered-down host therefore produces a visible pending
range, not a silent gap in the guarantee.

### 6.7 First transport

Restricted SSH with the receiver as a forced command: no shell, no PTY, no port/agent/X11
forwarding, no user rc; payload on stdin, response on stdout; the monitored host holds a
submission credential and nothing else; the receiver cannot be used to list, read, delete or
overwrite checkpoint history. These are properties to test, not intentions to document.

## 7. Staging and approvals

1. **This proposal** — review, and a decision on the off-box sink (§3.3).
2. **Implementation** on a branch, with tests. Nothing deployed.
3. **Dry-run verification** against the real store, read-only: genesis, chain build,
   signature verification from the public key alone, and every refusal path.
4. **Separate bounded approval** for deployment and the first live genesis, with a window —
   exactly as the evidence rebuild required.

Deployment is the gate. Code and tests are reversible; a live genesis against the certified
baseline is not.

## 8. Open questions for review

1. **Checkpoint host and transport.** The existing `JsonlCheckpointSink` is transport-agnostic. Which host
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

## 9. Implementation record

| Item | Commit | State |
| --- | --- | --- |
| §3.3 signing | `2779cca` | implemented, 19 tests |
| §3.1 evidence only + §3.2 genesis | `d472d17` | implemented |
| false-truncation fix | `97c8c59` | implemented, regression tested |
| §3.4 retention visibility | — | design only |
| §3.5 restore refusal | — | partial: `compare()` detects truncation and modification |

### Notarization product

| Item | Commit | State |
| --- | --- | --- |
| trust states, sink contract, receiver rules | `7b11bd1` | implemented, 27 tests |
| durable append-only store, submitter | `bf8b72b` | implemented |
| retry resubmits identical bytes | `09d0f13` | fixed |
| receipt timestamp from the checkpoint host | `93bead8` | fixed |
| signature covers the whole receipt | `8928798` | fixed |
| restricted SSH transport | — | implemented, 17 tests |

**Four more defects were found by testing and the dry run:**

3. `verify_receipt()` checked the signature over the payload and stopped, leaving the
   receipt's own displayed fields — head hash, length, chain id, key id — unsigned. It then
   checked them separately, which is the same mistake one level up: the proof covered the
   claim's contents but not the claim's identity.
4. The submitter rebuilt its payload on every call, so a retry after a dropped response had a
   different predecessor. Same length, different bytes, correctly rejected as a conflict —
   which disabled exactly the retry case idempotence exists for.
5. `received_at` was copied from the submitter's clock, making the "independent timestamp"
   supplied by the party being notarized. It now comes from the checkpoint host.
6. A retired key could submit, producing a receipt whose payload key id and receipt key id
   disagreed — a receipt that fails its own verification. Only the current key may submit;
   retired keys remain valid for verifying history.

Defects 3 and the earlier payload version are the same class, and the second was found only
after the first was fixed: **is every field the proof displays actually covered by the
proof?** The property tests now ask it of the whole receipt.

### Transport and checkpoint-host deployment

| Item | Commit | State |
| --- | --- | --- |
| restricted SSH transport | `79ac005` | implemented, 17 tests |
| validity floor on the first checkpoint | `523b8bf` | fixed |
| test helper repaired the values under test | `22a8901` | fixed |

**Deployment, steps 1-4 of the review's nine.** The checkpoint host runs the receiver from an
isolated venv on Python 3.12.16 with the signing extra; the private key was generated there
and has never existed anywhere else. Emily holds a submission credential and no key material:
a filesystem search found none, the key id and public key appear nowhere in its tree, and the
monitored-host guard tests pass.

Genesis is **declared, not observed**: the receiver must pin a genesis hash, but the genesis
link's hash includes its timestamp, so the hash did not exist until genesis was created. The
declared origin is `2026-12-04T00:00:00Z`, giving genesis hash
`27675f09315cdfcf58a8bab262896df2a764d0c4c037c389ced43baff97a9d5a`. This depends only on the
declared instant and the chain id, so it is knowable before genesis exists and the receiver is
configured before anything is submitted rather than learning its origin from the first thing
it sees. At the window the hash is recomputed and must match; a mismatch refuses.

The restrictions were tested rather than assumed: no shell through the submission key, PTY
refused, agent forwarding produces the receiver not a shell, no key material returned, and the
receiver answers a real request with a receipt timestamped by its own clock.

**A defect found by that verification.** A probe of length 0 with head hash `"x"` was
**accepted**, because it was the first checkpoint and nothing precedes the first checkpoint to
constrain it. It became the accepted head, so the real submission would have arrived with no
predecessor and been rejected for broken linkage — a test probe permanently poisoning the
store, presenting as a submitter bug. A first checkpoint is the weakest moment in the
protocol: nothing precedes it, so nothing constrains it. It now has a floor: length >= 1, and
the head hash must be a SHA-256 digest.

**Steps 5-7, through the real transport against the real receiver, on an isolated test chain
with its own store and credential, both removed afterwards.** Submit accepted; receipt verified
from public material alone; `received_at` from the checkpoint host's clock, distinct from
`submitted_at`; duplicate idempotent with no second entry; conflict rejected; replay rejected by
monotonicity; unavailable transport produced `Pending`. Cleanup verified: production store
absent, test entry and store removed, test credential removed.

**Defect from step 7, found and fixed: the submitter could not survive a restart.** A fresh
submitter had no memory of the last accepted checkpoint, sent no predecessor, and was correctly
refused for broken linkage — so after any restart of the monitored host's submitter it could
never submit again, permanently, and the write-only transport gave it no way to ask. It would
have presented as the receiver being broken, and it would have happened the first time the
monitored host rebooted after genesis.

Fixed at `4376dfd` by persisting the last accepted payload hash in the submitter's own state
file, written atomically and fsynced before the submission returns and loaded on construction,
so a restarted process resumes rather than starting from nothing. A `Pending` outcome still
does not advance the state. Unreadable state is treated as absent rather than guessed, because
a wrong predecessor looks like a conflict against our own history. For a genuinely lost state
file there is `adopt_linkage()`, a deliberate operator act taking the hash from the checkpoint
host's history rather than an automatic guess.

The alternative — letting a rejection carry the expected predecessor — was not taken: it would
make the receiver reveal something about its own history to the monitored host. It remains
available as a recovery path if the operator route proves too manual.

### Genesis completed

Executed 2026-12-04 at 09:30:01 CET inside the approved window, against `baf0f74`. One
submission, through the dedicated write-only credential, verified from public material alone.

| | |
| --- | --- |
| chain id | `emily-evidence` |
| length | 2,523 (2,522 evidence records + genesis) |
| head hash | `696f55de98f2be8a04785d54baf3e1cfa1747246b249b68fd3d710a42f3031a6` |
| payload hash | `3fe66d981ff65b9bce08c08aff2191b396ebdb0a382e9b8b4cc92db129b1ff0e` |
| genesis | `27675f09315cdfcf58a8bab262896df2a764d0c4c037c389ced43baff97a9d5a` |
| signature | `b4750c16bdd6b6446eb84511ce00b4442c27d1e8168cf9aa…` |
| key id | `04f24418710d39b2` |
| submitted / received | 1796373003 / 1796373004 |

The receipt's `received_at` is one second after `submitted_at` and comes from the checkpoint
host's own clock, which is the independent timestamp doing the thing it exists to do.
`predecessor` is `None`, correct for a first checkpoint.

**What this establishes:** an independent host accepted and signed this chain claim at that
time, under that key. **What it does not:** that the monitored chain is truthful. That is the
audit line, and this product does not cross it.

The receipt, `identity.json`, `config.json` and the private key (still `0600`) are preserved on
the checkpoint host. The submitter's linkage state is written on the monitored host. The
evidence store is unchanged at `2b094189d567…`.

No further chain extension, key rotation, new capture, deletion or audit claim is authorised.
Future checkpoints use the same receipt and linkage rules and take their own bounded review.

### The residual, settled

A compromised agent can submit a well-linked but fabricated head at a new length, and the
chain is rebuilt from the same store, so the claim is internally consistent. The signature
proves the checkpoint host signed the claim, not that the claim was true.

Per review: this is acceptable for the notarization product and is the notarized/audit line.
A periodic copy of the chain head would **not** fix it — a receiver seeing only summaries
cannot distinguish a genuine new head from a fabricated well-linked one, so the extra
comparison would be ceremony rather than independent evidence. The three states stay
explicit, and audit remains unavailable until the receiver verifies chain material itself.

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
design, and the questions in §8 are still open.*
