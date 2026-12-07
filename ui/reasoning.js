// Reasoning view — how a turn was reasoned, read from the Hermes message store.
//
// The server does the reading (and opens the store read-only); this file only
// renders. Two things it deliberately does not do: invent reasoning where none
// was recorded, and hide the fact that a step had none. A blank thought area
// would read as "it thought nothing", which is a different claim from "no
// reasoning was recorded for this turn".

const STORAGE_KEY = "agentDiaryUiStateV2";

// Default to whatever host served this page. Hardcoding 127.0.0.1:8041 would
// make the page talk to a different diary whenever it is opened from another
// machine or port -- which is exactly when someone would be looking at it.
function defaultApiBase() {
  if (window.location.protocol === "http:" || window.location.protocol === "https:") {
    return window.location.origin;
  }
  return "http://127.0.0.1:8041";
}

const state = {
  apiBase: defaultApiBase(),
  sessions: [],
  selectedSessionId: null,
  steps: [],
  truncated: false,
  messagesRead: 0,
};

const els = {
  apiBase: document.getElementById("apiBase"),
  statusDot: document.getElementById("statusDot"),
  reloadBtn: document.getElementById("reloadBtn"),
  sessionList: document.getElementById("sessionList"),
  sessionStatus: document.getElementById("sessionStatus"),
  steps: document.getElementById("steps"),
  stepsMeta: document.getElementById("stepsMeta"),
  stepsEmpty: document.getElementById("stepsEmpty"),
};

// ── server plumbing ──────────────────────────────────────────────────────

async function post(path, payload) {
  const response = await fetch(`${state.apiBase}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload || {}),
    signal: AbortSignal.timeout(30000),
  });
  const data = await response.json();
  if (!response.ok || data.ok === false) {
    const message = (data.error && data.error.message) || data.error || `HTTP ${response.status}`;
    throw new Error(message);
  }
  return data.result || data;
}

async function checkConnection() {
  if (!state.apiBase) {
    els.statusDot.className = "status-dot status-unknown";
    return;
  }
  try {
    const response = await fetch(`${state.apiBase}/status`, {
      method: "GET",
      signal: AbortSignal.timeout(3000),
    });
    els.statusDot.className = response.ok
      ? "status-dot status-connected"
      : "status-dot status-error";
    if (response.ok) {
      const status = await response.json();
      renderExposure(status.reasoning_access);
    }
  } catch (_err) {
    els.statusDot.className = "status-dot status-error";
    renderExposure(null);
  }
}

// Say who else can read this. A page showing private reasoning without stating
// its exposure leaves the reader to assume, and the safe assumption is wrong.
function renderExposure(mode) {
  const el = document.getElementById("exposure");
  if (!el) return;
  if (!mode) {
    el.textContent = "";
    el.className = "exposure";
    return;
  }
  const text = {
    loopback: "Loopback only — only this machine can read this page",
    lan: "Exposed on the network — anyone who can reach this server can read this",
    off: "Reasoning access is disabled",
  }[mode] || `Exposure mode: ${mode}`;
  el.textContent = text;
  el.className = `exposure exposure-${mode}`;
}

function persistApiBase() {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    const parsed = raw ? JSON.parse(raw) : {};
    parsed.apiBase = state.apiBase;
    localStorage.setItem(STORAGE_KEY, JSON.stringify(parsed));
  } catch (_err) {
    // A browser refusing localStorage must not stop the page working.
  }
}

function restoreApiBase() {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (raw) {
      const parsed = JSON.parse(raw);
      if (parsed.apiBase) state.apiBase = parsed.apiBase;
    }
  } catch (_err) {
    // Ignore malformed state and use the default.
  }
  els.apiBase.value = state.apiBase;
}

// ── formatting ───────────────────────────────────────────────────────────

function formatWhen(epochSeconds) {
  if (!epochSeconds) return "unknown time";
  const d = new Date(epochSeconds * 1000);
  return d.toLocaleString(undefined, {
    year: "numeric", month: "short", day: "numeric",
    hour: "2-digit", minute: "2-digit",
  });
}

function shorten(text, limit) {
  const flat = String(text || "").replace(/\s+/g, " ").trim();
  return flat.length > limit ? `${flat.slice(0, limit)}…` : flat;
}

// ── rendering ────────────────────────────────────────────────────────────

function renderSessions() {
  els.sessionList.textContent = "";
  if (!state.sessions.length) {
    els.sessionStatus.textContent = "No sessions with reasoning found.";
    return;
  }
  els.sessionStatus.textContent = `${state.sessions.length} sessions, newest first`;

  for (const session of state.sessions) {
    const li = document.createElement("li");
    li.className = "list-item session-item";
    if (session.session_id === state.selectedSessionId) li.classList.add("selected");

    const button = document.createElement("button");
    button.type = "button";
    button.className = "session-button";

    const title = document.createElement("span");
    title.className = "session-title";
    title.textContent = session.title || session.session_id;

    const meta = document.createElement("span");
    meta.className = "session-meta";
    meta.textContent =
      `${formatWhen(session.last_activity_at)} · ` +
      `${session.reasoning_count} reasoned of ${session.message_count}`;

    button.append(title, meta);
    button.addEventListener("click", () => selectSession(session.session_id));
    li.append(button);
    els.sessionList.append(li);
  }
}

function buildPart(label, text, className) {
  const wrap = document.createElement("div");
  wrap.className = `step-part ${className}`;
  const tag = document.createElement("span");
  tag.className = "step-label";
  tag.textContent = label;
  const body = document.createElement("div");
  body.className = "step-body";
  body.textContent = text;
  wrap.append(tag, body);
  return wrap;
}

function buildCollapsible(label, text, className, openByDefault) {
  const details = document.createElement("details");
  details.className = `step-part step-collapsible ${className}`;
  if (openByDefault) details.open = true;
  const summary = document.createElement("summary");
  summary.className = "step-label";
  summary.textContent = label;
  const body = document.createElement("pre");
  body.className = "step-body step-pre";
  body.textContent = text;
  details.append(summary, body);
  return details;
}

function renderSteps() {
  els.steps.textContent = "";
  els.stepsEmpty.hidden = state.steps.length > 0;
  if (!state.steps.length) {
    els.stepsMeta.textContent = "";
    return;
  }
  const reasoned = state.steps.filter((s) => s.thought).length;
  let meta = `${state.steps.length} turns · ${reasoned} with reasoning recorded`;
  if (state.truncated) {
    // Say so plainly. A silently shortened session reads as a complete one, and
    // a step missing its result then looks like the tool returned nothing.
    meta += ` · read stopped after ${state.messagesRead} messages, more remain`;
  }
  els.stepsMeta.textContent = meta;

  state.steps.forEach((step, index) => {
    const li = document.createElement("li");
    li.className = "step";

    const head = document.createElement("div");
    head.className = "step-head";
    const num = document.createElement("span");
    num.className = "step-number";
    num.textContent = `#${index + 1}`;
    const when = document.createElement("span");
    when.className = "step-when";
    when.textContent = formatWhen(step.timestamp);
    head.append(num, when);
    li.append(head);

    // Thought — the reason this page exists. A missing one is stated, not hidden.
    if (step.thought) {
      li.append(buildPart("THOUGHT", step.thought, "part-thought"));
    } else {
      const gap = document.createElement("div");
      gap.className = "step-part part-gap";
      gap.textContent = "No reasoning recorded for this turn.";
      li.append(gap);
    }

    if (step.tool_name) {
      const args = step.tool_arguments ? JSON.stringify(step.tool_arguments, null, 2) : "(no arguments)";
      li.append(buildCollapsible(`ACTION · ${step.tool_name}`, args, "part-action", false));
    }

    if (step.result) {
      li.append(buildCollapsible("RESULT", step.result, "part-result", false));
    }

    // Reply — visually distinct, per the design decision: what was said, as
    // opposed to what was thought.
    if (step.reply) {
      li.append(buildPart("REPLY", step.reply, "part-reply"));
    }

    els.steps.append(li);
  });
}

// ── data flow ────────────────────────────────────────────────────────────

async function loadSessions() {
  els.sessionStatus.textContent = "Loading…";
  try {
    const result = await post("/list_reasoning_sessions", { limit: 100 });
    state.sessions = result.sessions || [];
    if (!state.selectedSessionId && state.sessions.length) {
      state.selectedSessionId = state.sessions[0].session_id; // most recent
    }
    renderSessions();
    if (state.selectedSessionId) await loadSteps(state.selectedSessionId);
  } catch (err) {
    els.sessionStatus.textContent = `Could not load sessions: ${err.message}`;
  }
}

async function loadSteps(sessionId) {
  els.stepsMeta.textContent = "Loading…";
  try {
    const result = await post("/fetch_reasoning_steps", {
      session_id: sessionId,
      limit: 2000,
    });
    state.steps = result.steps || [];
    state.truncated = Boolean(result.truncated);
    state.messagesRead = result.messages_read || 0;
    renderSteps();
  } catch (err) {
    state.steps = [];
    state.truncated = false;
    renderSteps();
    els.stepsMeta.textContent = `Could not load steps: ${err.message}`;
  }
}

async function selectSession(sessionId) {
  state.selectedSessionId = sessionId;
  renderSessions();
  await loadSteps(sessionId);
}

// ── wiring ───────────────────────────────────────────────────────────────

els.reloadBtn.addEventListener("click", async () => {
  state.apiBase = els.apiBase.value.trim().replace(/\/+$/, "");
  persistApiBase();
  await checkConnection();
  await loadSessions();
});

els.apiBase.addEventListener("change", () => {
  state.apiBase = els.apiBase.value.trim().replace(/\/+$/, "");
  persistApiBase();
});

restoreApiBase();
checkConnection();
loadSessions();
