# HTTP API reference

The local server uses JSON request bodies and normally returns:

```json
{"ok": true, "result": {}}
```

Errors use `{"ok": false, "error": "..."}`. Keep the server on `127.0.0.1` unless the operator explicitly accepts private-network exposure; v0.1 write routes are unauthenticated.

## Core read routes

| Route | Effect | Use |
|---|---|---|
| `POST /search_memory` | read-only | broad cross-session recall |
| `POST /search_work_trace` | read-only | operational evidence |
| `POST /search_all` | read-only | combined search |
| `POST /list_entries` | read-only | timeline/browse |
| `POST /fetch_entry_detail` | read-only | raw entry plus attached layers |
| `POST /semantic/preview` | read-only | bounded source-linked semantic situation preview |
| `POST /list_imports` | read-only | import batches |
| `POST /list_reasoning_sessions` | read-only | sessions that have reasoning, newest first |
| `POST /fetch_reasoning_steps` | read-only | how one session's turns were reasoned |

Example:

```bash
curl -sS -X POST http://127.0.0.1:8041/search_memory \
  -H 'Content-Type: application/json' \
  -d '{"query":"release checklist","limit":5}'
```

## Reasoning view

Both routes are **gated and read a server-configured store**.

`POST /list_reasoning_sessions` takes an optional `limit` (capped at 500) and
returns sessions that have reasoning, most recent first, with message and
reasoning counts.

`POST /fetch_reasoning_steps` takes `session_id` (defaulting to the most recent
session) and an optional `limit` (capped at 2000), and returns the assistant
turns in order with their thought, action, arguments, result, and reply. Because
`limit` bounds *messages read* rather than steps returned, the response also
carries `messages_read` and `truncated`, so a caller can tell a cut-off window
from a turn whose tool result genuinely fell outside it.

**Access.** Reasoning is loopback-only by default, regardless of how the service
is bound, and is refused with `403` and `error.code: reasoning_access_denied`
otherwise. Set `AGENT_DIARY_REASONING_ACCESS` to `lan` to allow network access, or
`off` to refuse everyone. See [Reasoning view](reasoning-view.md).

**The store path is not a request parameter.** It resolves from
`AGENT_DIARY_HERMES_STATE_DB`, else `$HERMES_HOME/state.db`, else
`~/.hermes/state.db`. Read-only stops writes, not disclosure — a caller-controlled
path would let this service open any readable SQLite file on the host. Symlinks
are refused.

A turn with no reasoning recorded returns `thought: null`. That is a real state
and should be rendered as a gap, not as an empty string. An unsupported store
returns a readable error naming the missing column rather than an internal error.

## Semantic preview

`POST /semantic/preview` requires `topic` and `purpose` (`current_status`, `decision_rationale`, or `next_action`). Optional `limit` and `char_budget` are hard-capped by the handler. The response includes `read_only: true`, rendered `preview` text, and a structured `situation` with source references and inference notes. It does not record belief exposure and is not part of automatic recall.

## Local write/import routes

`/append_entry`, `/append_work_trace`, `/attach_artifact`, `/append_overlay`, import routes, and derived refresh routes write to the local diary. Preserve truthful source metadata and do not expose these routes publicly.

## Graph routes

Graph read routes include `/graph/find_entity`, `/graph/get_entity`, `/graph/neighbors`, `/graph/search`, `/graph/explain_fact`, `/graph/get_subgraph`, `/graph/queue_status`, `/graph/backfill_status`, and `/graph/export`.

Graph write/operation routes include `/graph/add_fact`, `/graph/correct_fact`, `/graph/merge_alias`, `/graph/split_entity`, `/graph/backfill`, `/graph/enqueue_recent`, `/graph/claim_jobs`, `/graph/submit_extraction`, and `/graph/fail_extraction`.

Graph extraction jobs are local queue operations; the extractor is a separate process and may call an external model. See [Knowledge graph](knowledge-graph.md).

## Belief routes

| Route | Effect |
|---|---|
| `POST /recall_beliefs` | returns a bounded recall block and records surfaced facts |
| `POST /list_beliefs` | read-only ranking for UI/inspection |
| `POST /confirm_beliefs` | human usefulness confirmation; adjusts use signal |
| `POST /credit_beliefs` | explicit corroboration credit path |

Do not use `/recall_beliefs` to populate a passive UI: it has an exposure side effect. See [Belief layer](belief-layer.md).

## Discover safely

This guide groups the stable concepts rather than duplicating every field of a fast-moving v0.1 surface. Inspect `agent-diary --help` and the local server routes for the installed version before automating a write flow. Test with synthetic data first.