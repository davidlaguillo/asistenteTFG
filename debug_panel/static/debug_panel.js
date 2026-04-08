const body = document.body;
const apiBase = body.dataset.apiBase || "/debug/api";
const wsPath = body.dataset.wsPath || "/debug/ws";

const state = {
  calls: new Map(),
  events: new Map(),
  selectedCallId: null,
  socket: null,
  reconnectTimer: null,
};

const elements = {
  wsStatus: document.getElementById("wsStatus"),
  callsList: document.getElementById("callsList"),
  refreshCalls: document.getElementById("refreshCalls"),
  emptyState: document.getElementById("emptyState"),
  callWorkspace: document.getElementById("callWorkspace"),
  callStatusLabel: document.getElementById("callStatusLabel"),
  callTitle: document.getElementById("callTitle"),
  callBadges: document.getElementById("callBadges"),
  fromNumber: document.getElementById("fromNumber"),
  toNumber: document.getElementById("toNumber"),
  lastUserText: document.getElementById("lastUserText"),
  lastAgentText: document.getElementById("lastAgentText"),
  timeline: document.getElementById("timeline"),
  trace: document.getElementById("trace"),
  traceFilter: document.getElementById("traceFilter"),
  showSummary: document.getElementById("showSummary"),
  showRuntime: document.getElementById("showRuntime"),
};

function wsUrl() {
  const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
  return `${protocol}//${window.location.host}${wsPath}`;
}

async function fetchJson(url) {
  const response = await fetch(url, { headers: { Accept: "application/json" } });
  if (!response.ok) {
    throw new Error(`HTTP ${response.status}`);
  }
  return response.json();
}

function setWsStatus(label, className) {
  elements.wsStatus.textContent = label;
  elements.wsStatus.className = `pill ${className}`;
}

function sortCalls() {
  return [...state.calls.values()].sort((left, right) => {
    if (left.status !== right.status) {
      return left.status === "active" ? -1 : 1;
    }
    return (right.updated_at || "").localeCompare(left.updated_at || "");
  });
}

function ensureSelectedCall() {
  if (state.selectedCallId && state.calls.has(state.selectedCallId)) {
    return;
  }
  const nextCall = sortCalls()[0];
  state.selectedCallId = nextCall ? nextCall.call_id : null;
}

function upsertCall(call) {
  if (!call || !call.call_id) {
    return;
  }
  const prev = state.calls.get(call.call_id) || {};
  state.calls.set(call.call_id, { ...prev, ...call });
}

function removeCall(callId) {
  state.calls.delete(callId);
  state.events.delete(callId);
  if (state.selectedCallId === callId) {
    state.selectedCallId = null;
    ensureSelectedCall();
  }
  render();
}

function appendEvent(event) {
  if (!event || !event.call_id) {
    return;
  }
  const current = state.events.get(event.call_id) || [];
  current.push(event);
  if (current.length > 500) {
    current.splice(0, current.length - 500);
  }
  state.events.set(event.call_id, current);
}

function isTimelineEvent(event) {
  if (event.stream === "summary") {
    return true;
  }
  return [
    "phase",
    "transcript_final",
    "forced_partial",
    "forced_upgrade",
    "think_done",
    "tts_ready",
    "tts_interrupted",
    "commit",
    "rollback",
    "transfer_requested",
    "background_job_completed",
    "background_job_error",
    "call_stop",
  ].includes(event.kind);
}

function eventTone(event) {
  const kind = event.kind || "";
  if (kind.includes("error") || kind === "rollback") {
    return "is-error";
  }
  if (kind.includes("tool")) {
    return "is-tool";
  }
  if (kind === "user" || kind.startsWith("transcript")) {
    return "is-user";
  }
  if (event.stream === "runtime") {
    return "is-runtime";
  }
  return "";
}

function formatTime(ts) {
  if (!ts) {
    return "-";
  }
  return new Date(ts).toLocaleTimeString("es-ES", {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

function compactText(text, fallback = "-") {
  if (!text) {
    return fallback;
  }
  return String(text).trim();
}

function summarizeEvent(event) {
  const payload = event.payload || {};
  if (event.stream === "summary") {
    return compactText(
      payload.text ||
        payload.summary ||
        payload.detail ||
        payload.tool ||
        payload.status ||
        JSON.stringify(payload)
    );
  }
  return compactText(
    payload.text ||
      payload.reason ||
      payload.tool ||
      payload.backend ||
      payload.target ||
      payload.error ||
      payload.status ||
      JSON.stringify(payload)
  );
}

function prettyPayload(event) {
  return JSON.stringify(event.payload || {}, null, 2);
}

function renderCalls() {
  const calls = sortCalls();
  if (!calls.length) {
    elements.callsList.innerHTML = '<div class="empty-feed">No hay llamadas activas ahora mismo.</div>';
    return;
  }
  elements.callsList.innerHTML = calls
    .map((call) => {
      const activeClass = call.call_id === state.selectedCallId ? "is-selected" : "";
      const statusClass = call.status === "active" ? "badge-active" : "badge-ended";
      const summary = compactText(call.last_agent_text || call.last_user_text, "Esperando eventos...");
      return `
        <button class="call-row ${activeClass}" data-call-id="${call.call_id}" type="button">
          <div class="call-row-head">
            <strong>${call.call_id}</strong>
            <span class="badge ${statusClass}">${call.status || "active"}</span>
          </div>
          <p>${compactText(call.from_number, "origen desconocido")} → ${compactText(call.to_number, "destino desconocido")}</p>
          <div class="call-row-meta">
            <span>${compactText(call.phase, "sin fase")}${call.agent_state ? ` · ${call.agent_state}` : ""}</span>
            <time>${formatTime(call.updated_at)}</time>
          </div>
          <p>${summary}</p>
        </button>
      `;
    })
    .join("");

  elements.callsList.querySelectorAll("[data-call-id]").forEach((button) => {
    button.addEventListener("click", () => selectCall(button.dataset.callId));
  });
}

function renderHeader(call) {
  if (!call) {
    return;
  }
  elements.callStatusLabel.textContent = call.status === "active" ? "Llamada activa" : "Llamada finalizada";
  elements.callTitle.textContent = `${call.call_id}`;
  elements.fromNumber.textContent = compactText(call.from_number);
  elements.toNumber.textContent = compactText(call.to_number);
  elements.lastUserText.textContent = compactText(call.last_user_text);
  elements.lastAgentText.textContent = compactText(call.last_agent_text);

  const badges = [
    `<span class="badge ${call.status === "active" ? "badge-active" : "badge-ended"}">${compactText(call.status, "active")}</span>`,
    `<span class="badge badge-phase">${compactText(call.phase, "sin fase")}</span>`,
    `<span class="badge">${compactText(call.agent_state, "sin estado")}</span>`,
    `<span class="badge">turno ${compactText(call.turn_id, "-")}</span>`,
    `<span class="badge">epoch ${compactText(call.epoch, "-")}</span>`,
    `<span class="badge">VAD ${compactText(call.vad, "-")}</span>`,
    `<span class="badge">DG ${compactText(call.dg, "-")}</span>`,
    `<span class="badge">RMS ${compactText(call.rms, "-")}</span>`,
    `<span class="badge">${compactText(call.audio, "-")}</span>`,
  ];
  if (call.last_tool) {
    badges.push(`<span class="badge">tool ${call.last_tool}</span>`);
  }
  if (call.last_error) {
    badges.push(`<span class="badge badge-error">${call.last_error}</span>`);
  }
  elements.callBadges.innerHTML = badges.join("");
}

function renderTimeline(events) {
  const items = events.filter(isTimelineEvent);
  if (!items.length) {
    elements.timeline.innerHTML = '<div class="empty-feed">Todavía no hay eventos visibles para esta llamada.</div>';
    return;
  }
  elements.timeline.innerHTML = items
    .map((event) => `
      <div class="timeline-item ${eventTone(event)}">
        <div class="event-head">
          <strong>${event.stream === "summary" ? "Resumen" : "Runtime"}</strong>
          <span class="event-kind">${event.kind}</span>
        </div>
        <div class="event-meta">${formatTime(event.ts_iso)} · ${compactText(event.phase, "sin fase")}${event.agent_state ? ` · ${event.agent_state}` : ""}</div>
        <div class="event-body">${summarizeEvent(event)}</div>
      </div>
    `)
    .join("");
}

function renderTrace(events) {
  const filter = (elements.traceFilter.value || "").trim().toLowerCase();
  const allowSummary = elements.showSummary.checked;
  const allowRuntime = elements.showRuntime.checked;

  const items = events.filter((event) => {
    if (event.kind === "snapshot") {
      return false;
    }
    if (event.stream === "summary" && !allowSummary) {
      return false;
    }
    if (event.stream === "runtime" && !allowRuntime) {
      return false;
    }
    if (!filter) {
      return true;
    }
    const haystack = `${event.kind} ${event.stream} ${event.phase || ""} ${event.agent_state || ""} ${JSON.stringify(event.payload || {})}`.toLowerCase();
    return haystack.includes(filter);
  });

  if (!items.length) {
    elements.trace.innerHTML = '<div class="empty-feed">No hay eventos que coincidan con el filtro actual.</div>';
    return;
  }

  elements.trace.innerHTML = items
    .map((event) => `
      <div class="trace-item ${eventTone(event)}">
        <div class="event-head">
          <strong>${formatTime(event.ts_iso)}</strong>
          <span class="event-kind">${event.stream}.${event.kind}</span>
        </div>
        <div class="event-meta">fase=${compactText(event.phase, "-")} · estado=${compactText(event.agent_state, "-")} · turno=${compactText(event.turn_id, "-")} · epoch=${compactText(event.epoch, "-")}</div>
        <div class="event-body">${summarizeEvent(event)}</div>
        <details>
          <summary>Payload</summary>
          <pre>${prettyPayload(event)}</pre>
        </details>
      </div>
    `)
    .join("");
}

function render() {
  ensureSelectedCall();
  renderCalls();

  const call = state.selectedCallId ? state.calls.get(state.selectedCallId) : null;
  if (!call) {
    elements.emptyState.hidden = false;
    elements.callWorkspace.hidden = true;
    return;
  }

  elements.emptyState.hidden = true;
  elements.callWorkspace.hidden = false;
  renderHeader(call);
  const events = state.events.get(call.call_id) || [];
  renderTimeline(events);
  renderTrace(events);
}

async function loadCalls() {
  const payload = await fetchJson(`${apiBase}/calls`);
  for (const call of payload.calls || []) {
    upsertCall(call);
  }
  ensureSelectedCall();
  render();
  if (state.selectedCallId) {
    await loadCall(state.selectedCallId, true);
  }
}

async function loadCall(callId, forceRender = true) {
  const payload = await fetchJson(`${apiBase}/calls/${encodeURIComponent(callId)}`);
  upsertCall(payload.call);
  state.events.set(callId, payload.events || []);
  state.selectedCallId = callId;
  if (forceRender) {
    render();
  }
}

async function selectCall(callId) {
  if (!callId) {
    return;
  }
  try {
    await loadCall(callId);
  } catch (error) {
    console.error("No se pudo cargar la llamada", error);
  }
}

function handleBootstrap(message) {
  for (const call of message.calls || []) {
    upsertCall(call);
  }
  if (message.call) {
    upsertCall(message.call);
    state.events.set(message.call.call_id, message.events || []);
    state.selectedCallId = message.call.call_id;
  }
  ensureSelectedCall();
  render();
}

function handleSocketMessage(message) {
  if (!message || !message.type) {
    return;
  }
  if (message.type === "bootstrap") {
    handleBootstrap(message);
    return;
  }
  if (message.type === "snapshot" && message.call) {
    upsertCall(message.call);
    render();
    return;
  }
  if (message.type === "event" && message.event) {
    appendEvent(message.event);
    render();
    return;
  }
  if (message.type === "purge" && message.call_id) {
    removeCall(message.call_id);
  }
}

function connectSocket() {
  if (state.socket) {
    state.socket.close();
  }
  setWsStatus("Conectando", "pill pill-muted");
  const socket = new WebSocket(wsUrl());
  state.socket = socket;

  socket.addEventListener("open", () => {
    setWsStatus("Conectado", "pill pill-live");
  });

  socket.addEventListener("message", (event) => {
    try {
      handleSocketMessage(JSON.parse(event.data));
    } catch (error) {
      console.error("Mensaje WS inválido", error);
    }
  });

  socket.addEventListener("close", () => {
    setWsStatus("Reconectando", "pill pill-muted");
    window.clearTimeout(state.reconnectTimer);
    state.reconnectTimer = window.setTimeout(connectSocket, 1500);
  });

  socket.addEventListener("error", () => {
    socket.close();
  });
}

function bindControls() {
  elements.refreshCalls.addEventListener("click", () => {
    loadCalls().catch((error) => console.error(error));
  });
  elements.traceFilter.addEventListener("input", render);
  elements.showSummary.addEventListener("change", render);
  elements.showRuntime.addEventListener("change", render);
}

async function init() {
  bindControls();
  try {
    await loadCalls();
  } catch (error) {
    console.error("No se pudieron cargar las llamadas", error);
  }
  connectSocket();
}

init();
