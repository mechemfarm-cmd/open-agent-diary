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

The store is not part of the diary's data root, and **its path is server
configuration, never request input.** Read-only stops writes; it does not stop
disclosure. A caller who could name a path could ask the service to open any
readable SQLite file on the host and hand back its contents, which would turn a
reasoning viewer into a general database reader. The path is therefore resolved
once from the environment:

```
AGENT_DIARY_HERMES_STATE_DB   an explicit path, if set
HERMES_HOME                   otherwise $HERMES_HOME/state.db
                              otherwise ~/.hermes/state.db
```

Symlinks are refused — a symlink inside an allowed directory can point anywhere,
so resolving first and checking the target afterwards would be checking the wrong
path.

Two consequences worth stating plainly:

- **The connection is read-only.** The database is opened with SQLite's `mode=ro`
  parameter, so a write raises rather than succeeding. A browse session leaves the
  file untouched.
- **The store is not the diary's to guarantee.** It belongs to Hermes and may
  change shape between versions. One module (`hermes_reasoning.py`) knows its
  schema and validates it once at open, so a renamed column is reported as an
  unsupported schema naming the column — not as a generic 500 from somewhere
  deeper.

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

## Who can read it

Reasoning is a more candid content class than the rest of the diary. A visible
reply is written to be read by someone; reasoning is written for the model itself,
and tool arguments and results are whatever the tools were handed — which can
include credentials, personal data, or private prompts.

So reasoning is **loopback by default**, regardless of how the diary itself is
bound, and reaching it from another machine is an explicit operator decision:

```
AGENT_DIARY_REASONING_ACCESS=loopback   default — only clients on this machine
AGENT_DIARY_REASONING_ACCESS=off        refuse everyone, including loopback
AGENT_DIARY_REASONING_ACCESS=lan        any client that can reach the service
```

An unrecognised value falls back to `loopback`, so a typo cannot widen access.
The mode is reported by `/status` and displayed on the page — a reader should
learn who else can see this before reading, not after.

Treat network exposure as a security decision, not a convenience setting. A
local-network bind without authentication is not the same thing as private local
access.

## Limits

- **It is an explanation, not a transcript of computation.** What is shown is the
  model's own account of its reasoning, generated as it works. It is useful and
  it is not a literal record of what happened inside the model.
- **A long session may be truncated.** The read window is bounded by messages, and
  the page says so when it stops early rather than presenting a shortened session
  as a complete one.
- **Historical only.** There is no live-follow mode. The page reads what has
  already been recorded.

## Related

- [HTTP API reference](api-reference.md) — the two routes behind the page
- [Privacy model](privacy-model.md) — what the diary stores and why
- [Operating guide](operating-guide.md) — running the service
