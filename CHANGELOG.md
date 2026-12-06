# Changelog

## Unreleased

### Added

- Reasoning view: a page for reading how a turn was reasoned — thought, action, result, and the visible reply, in one place. It reads the reasoning Hermes already records alongside its messages, opened read-only, so it adds no capture and no live feed. Turns with no reasoning recorded say so rather than rendering blank.
- `POST /list_reasoning_sessions` and `POST /fetch_reasoning_steps` expose the same data to the API.

### Documentation

- Documented the reasoning view, including why a missing thought is rendered as a stated gap rather than an empty area.
- Reframed the project as early, working open-source software: useful today, actively evolving, and explicit about privacy, backup, and operational limits.
- Added first-run, operating, import-pipeline, knowledge-graph, belief-layer, MCP, CLI, and API documentation.
- Documented the graph enqueue-and-drain requirement so a new installation cannot mistake a growing extraction queue for a working graph.
- Documented the belief UI and recall side effects; clarified that belief ranking is derived, provisional where appropriate, and not yet validated by long-term use.
- Corrected stale CLI examples for global `--json` and `produce-conversation-briefs`.


All notable changes to Open Agent Diary will be documented here.

## 0.1.0 - public repo candidate

Initial public repository candidate. No formal tagged GitHub Release has been cut yet.

### Added

- Local Python service with static browser UI.
- Append-only raw entry store plus SQLite metadata/search index.
- Synthetic demo import flow.
- Generated conversation briefs, compressed search memory, open-loop analysis, and work-trace records as inspectable secondary layers.
- `doctor` consistency checks.
- Browser UI for search, browse, raw source-record reading, annotation/correction, summaries, and advanced provenance inspection.
- Date-like search handling and clearer browse pagination state.
- Transparent monthly archived-entry storage for old raw JSON files.
- CI checks for backend tests and compile validation.

### Security / privacy

- Loopback-first server defaults and documentation.
- Same-origin CORS behavior instead of wildcard CORS.
- Browser UI XSS hardening for API-controlled/imported fields.
- Public repository contains synthetic examples only; runtime `data/` is ignored.

### Known limitations

- The v0.1 API has unauthenticated write routes; do not expose it casually on LAN/public networks.
- The Tauri shell is experimental/development-only and does not yet manage the Python backend lifecycle.
