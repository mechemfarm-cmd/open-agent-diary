# Reasoning view

A page for reading how a turn was reasoned: what was thought, what was done, what
came back, and what was said. Open it from the **Reasoning** link in the diary
topbar, or directly at `/reasoning.html`.

This is a reading tool, not a live feed. It shows the past on request and stays
out of the way otherwise.

## Where the data comes from

Hermes records the model's reasoning for each assistant message in its own
message store, alongside the message itself. Agent Diary does not collect it and
does not import it — the page reads that store directly.

The store is not part of the diary's data root. By default the page reads
`~/.hermes/state.db`; a deployment can point elsewhere by passing `state_db` on
either route (see the [HTTP API reference](api-reference.md)).

Two consequences worth stating plainly:

- **The connection is read-only.** The database is opened with SQLite's `mode=ro`
  parameter, so a write raises rather than succeeding. The diary cannot alter the
  store it reads from, and a browse session leaves the file untouched.
- **The store is not the diary's to guarantee.** It belongs to Hermes and may
  change shape between versions. One module (`hermes_reasoning.py`) knows its
  schema, so a change breaks one file and its tests rather than the whole feature.

## What a step shows

Each assistant turn renders as up to four parts:

| Part | Meaning |
|---|---|
| **Thought** | the reasoning recorded for that turn |
| **Action** | the tool it called and the arguments it used |
| **Result** | what that tool returned |
| **Reply** | the visible answer, in its own colour |

Action and result are collapsed by default. The page exists to be read for
reasoning, not scrolled past for tool output.

## Gaps are shown, not hidden

Not every turn has reasoning recorded — on a large session, roughly one turn in
thirty. Those turns say **"No reasoning recorded for this turn"** rather than
rendering an empty area.

That distinction is deliberate. A blank space reads as "it thought nothing",
which is a claim; the honest statement is that no reasoning was recorded, which
is a different and weaker claim. A reader drawing conclusions about how a system
works needs to be able to tell those apart.

## Limits

- **It is an explanation, not a transcript of computation.** What is shown is the
  model's own account of its reasoning, generated as it works. It is useful and
  it is not a literal record of what happened inside the model.
- **It is private content.** Reasoning is often more candid than the visible
  reply. Keep the server on `127.0.0.1` unless the operator explicitly accepts
  private-network exposure, exactly as for the rest of the diary.
- **Historical only.** There is no live-follow mode. The page reads what has
  already been recorded.

## Related

- [HTTP API reference](api-reference.md) — the two routes behind the page
- [Privacy model](privacy-model.md) — what the diary stores and why
- [Operating guide](operating-guide.md) — running the service
