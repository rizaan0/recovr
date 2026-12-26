const state = {
  view: "overview",
  incidentId: null,
  data: null,
};

async function getJson(url, options) {
  const response = await fetch(url, options);
  if (!response.ok) {
    throw new Error(`${url} returned ${response.status}`);
  }
  return response.json();
}

function statusClass(value) {
  if (value === "ok" || value === "healthy" || value === "up" || value === "resolved" || value === "succeeded") return "ok";
  if (value === "unknown" || value === "stale" || value === "warming" || value === "inconclusive" || value === "observed" || value === "pending") return "unknown";
  if (value === "anomalous" || value === "open" || value === "reopened" || value === "down" || value === "failed" || value === "blocked" || value === "rejected") return "bad";
  return "warn";
}

function text(value) {
  return value === null || value === undefined || value === "" ? "unknown" : String(value);
}

function number(value, digits = 1) {
  return typeof value === "number" ? value.toFixed(digits) : "unknown";
}

async function load() {
  const [self, coverage, services, incidents, graph, anomalies, recovery] = await Promise.all([
    getJson("/v1/self"),
    getJson("/v1/coverage"),
    getJson("/v1/services"),
    getJson("/v1/incidents"),
    getJson("/v1/graph"),
    getJson("/v1/anomalies"),
    getJson("/v1/recovery"),
  ]);
  const details = {};
  for (const service of services.services) {
    const [health, resources, features] = await Promise.all([
      getJson(`/v1/services/${service}/health`),
      getJson(`/v1/services/${service}/resources`),
      getJson(`/v1/services/${service}/features`),
    ]);
    details[service] = { health, resources, features: features.features };
  }
  state.data = { self, coverage, services: services.services, incidents: incidents.incidents, graph, anomalies, recovery, details };
  document.getElementById("self-status").textContent = `FailGuard ${self.status}`;
  document.getElementById("self-status").className = `pill ${statusClass(self.status)}`;
  document.getElementById("updated-at").textContent = `Updated ${new Date().toLocaleTimeString()}`;
  render();
}

function render() {
  if (!state.data) return;
  renderOverview();
  renderServices();
  renderIncidents();
  renderRecovery();
  renderDetail();
  renderGraph();
  renderHistory();
}

function renderOverview() {
  const open = state.data.incidents.filter((item) => item.status !== "resolved");
  const cards = state.data.services.map((service) => {
    const cover = state.data.coverage.coverage[service] || {};
    return `<article class="card"><h3>${service}</h3><p class="${statusClass(cover.status)}">${text(cover.status)}</p><p class="muted">telemetry ${text(cover.telemetry)}</p></article>`;
  }).join("");
  document.getElementById("view-overview").innerHTML = `
    <h2>Application overview</h2>
    <div class="grid">
      <article class="card"><h3>Open incidents</h3><p>${open.length}</p></article>
      <article class="card"><h3>FailGuard RSS</h3><p>${number((state.data.self.rss_bytes || 0) / 1048576, 1)} MiB</p></article>
      <article class="card"><h3>Observed services</h3><p>${state.data.services.length}</p></article>
    </div>
    <h3>Monitoring status</h3>
    <div class="grid">${cards}</div>
  `;
}

function renderServices() {
  const rows = state.data.services.map((service) => {
    const item = state.data.details[service];
    const features = item.features || {};
    return `<tr>
      <td>${service}</td>
      <td class="${statusClass(item.health.status)}">${text(item.health.status)}</td>
      <td>${text(item.resources.status)}</td>
      <td>${number(features.cpu_percent)}</td>
      <td>${features.memory_rss_bytes == null ? "unknown" : Math.round(features.memory_rss_bytes / 1048576) + " MiB"}</td>
      <td>${number(features.latency_ms)}</td>
      <td>${features.error_rate == null ? "unknown" : number(features.error_rate, 2)}</td>
    </tr>`;
  }).join("");
  document.getElementById("view-services").innerHTML = `
    <h2>Services</h2>
    <table>
      <thead><tr><th>Service</th><th>Health</th><th>Resources</th><th>CPU %</th><th>Memory</th><th>Latency ms</th><th>Error rate</th></tr></thead>
      <tbody>${rows}</tbody>
    </table>
  `;
}

function incidentRows(items) {
  return items.map((item) => {
    const cause = item.diagnosis && item.diagnosis.causes && item.diagnosis.causes[0] ? item.diagnosis.causes[0].node : "none";
    return `<tr>
      <td><button class="linkish" data-incident="${item.id}">#${item.id}</button></td>
      <td class="${statusClass(item.status)}">${item.status}</td>
      <td>${item.services.join(", ")}</td>
      <td>${cause}</td>
      <td>${item.diagnosis ? item.diagnosis.status : "pending"}</td>
    </tr>`;
  }).join("") || `<tr><td colspan="5">No incidents</td></tr>`;
}

function renderIncidents() {
  const active = state.data.incidents.filter((item) => item.status !== "resolved");
  const resolved = state.data.incidents.filter((item) => item.status === "resolved");
  document.getElementById("view-incidents").innerHTML = `
    <h2>Active incidents</h2>
    <table><thead><tr><th>ID</th><th>Status</th><th>Services</th><th>Likely cause</th><th>Diagnosis</th></tr></thead><tbody>${incidentRows(active)}</tbody></table>
    <h2>Resolved incidents</h2>
    <table><thead><tr><th>ID</th><th>Status</th><th>Services</th><th>Likely cause</th><th>Diagnosis</th></tr></thead><tbody>${incidentRows(resolved)}</tbody></table>
  `;
}

function evidenceList(items) {
  if (!items || !items.length) return "<p class='muted'>None recorded</p>";
  return `<ul class="evidence">${items.map((item) => `<li>${item.detail}</li>`).join("")}</ul>`;
}

function renderDetail() {
  const section = document.getElementById("view-detail");
  if (!state.incidentId) {
    section.innerHTML = "";
    return;
  }
  const item = state.data.incidents.find((row) => row.id === state.incidentId);
  if (!item) {
    section.innerHTML = "<p>Incident is no longer available.</p>";
    return;
  }
  const diagnosis = item.diagnosis || {};
  const causes = (diagnosis.causes || []).map((cause) => `
    <article class="card">
      <h3>${cause.node}</h3>
      <p>rank ${cause.rank} · ${cause.confidence || diagnosis.confidence}</p>
      <h4>Supporting</h4>${evidenceList(cause.supporting)}
      <h4>Contradicting</h4>${evidenceList(cause.contradicting)}
      <h4>Missing</h4>${evidenceList(cause.missing)}
    </article>
  `).join("") || `<p class="muted">No cause selected. Diagnosis status: ${text(diagnosis.status)}</p>`;
  const timeline = (item.timeline || []).map((event) => `<tr><td>${new Date(event.at * 1000).toLocaleTimeString()}</td><td>${event.kind}</td><td>${event.detail}</td></tr>`).join("");
  section.innerHTML = `
    <h2>Incident #${item.id}</h2>
    <p class="${statusClass(item.status)}">${item.status}</p>
    <p>Services: ${item.services.join(", ")}</p>
    <p>Affected: ${(diagnosis.affected_services || []).join(", ") || "none recorded"}</p>
    <div class="actions">
      <button data-ack="${item.id}">Acknowledge</button>
      <button data-resolve="${item.id}">Resolve</button>
      <button data-back="incidents">Back</button>
    </div>
    <div class="grid">${causes}</div>
    <h3>Timeline</h3>
    <table><thead><tr><th>Time</th><th>Event</th><th>Detail</th></tr></thead><tbody>${timeline}</tbody></table>
  `;
}

function renderRecovery() {
  const recovery = state.data.recovery || { mode: "observe", allowlist: [], actions: [], audit: [] };
  const allowlist = (recovery.allowlist || []).join(", ") || "none";
  const actionRows = (recovery.actions || []).slice().reverse().map((item) => {
    const buttons = item.status === "pending" || item.status === "observed"
      ? `<button data-approve="${item.id}">Approve</button> <button data-reject="${item.id}">Reject</button>`
      : "";
    return `<tr>
      <td>${item.id}</td>
      <td>${item.incident_id}</td>
      <td>${item.service}</td>
      <td class="${statusClass(item.status)}">${item.status}</td>
      <td>${text(item.reason)}</td>
      <td>${buttons}</td>
    </tr>`;
  }).join("") || `<tr><td colspan="6">No recovery actions</td></tr>`;
  const auditRows = (recovery.audit || []).slice().reverse().map((item) => `
    <tr>
      <td>${new Date(item.at * 1000).toLocaleTimeString()}</td>
      <td>${item.action_id}</td>
      <td>${item.service}</td>
      <td>${item.event}</td>
      <td>${item.reason}</td>
    </tr>
  `).join("") || `<tr><td colspan="5">No recovery audit records</td></tr>`;
  document.getElementById("view-recovery").innerHTML = `
    <h2>Recovery</h2>
    <div class="grid">
      <article class="card"><h3>Mode</h3><p>${text(recovery.mode)}</p></article>
      <article class="card"><h3>Restart allowlist</h3><p>${allowlist}</p></article>
      <article class="card"><h3>Retry budget</h3><p>${text(recovery.max_attempts)}</p></article>
    </div>
    <p class="muted">The dashboard can approve a recorded recommendation. It cannot control containers directly.</p>
    <h3>Recommendations and executions</h3>
    <table>
      <thead><tr><th>ID</th><th>Incident</th><th>Service</th><th>Status</th><th>Reason</th><th></th></tr></thead>
      <tbody>${actionRows}</tbody>
    </table>
    <h3>Audit log</h3>
    <table>
      <thead><tr><th>Time</th><th>Action</th><th>Service</th><th>Event</th><th>Reason</th></tr></thead>
      <tbody>${auditRows}</tbody>
    </table>
  `;
}

function renderGraph() {
  const graph = state.data.graph;
  const nodes = graph.nodes || [];
  const edges = graph.edges || [];
  const width = 900;
  const height = 420;
  const points = {};
  nodes.forEach((node, index) => {
    const angle = (Math.PI * 2 * index) / Math.max(nodes.length, 1) - Math.PI / 2;
    points[node.id] = { x: width / 2 + Math.cos(angle) * 150, y: height / 2 + Math.sin(angle) * 130 };
  });
  const lines = edges.map((edge) => {
    const from = points[edge.source];
    const to = points[edge.target];
    if (!from || !to) return "";
    return `<line x1="${from.x}" y1="${from.y}" x2="${to.x}" y2="${to.y}" stroke="#1f4f46" stroke-width="2"></line>
      <text x="${(from.x + to.x) / 2}" y="${(from.y + to.y) / 2}" font-size="11" fill="#5d6775">${edge.status}</text>`;
  }).join("");
  const circles = nodes.map((node) => {
    const point = points[node.id];
    return `<g class="node" data-node="${node.id}">
      <circle cx="${point.x}" cy="${point.y}" r="28" fill="#fffdf8" stroke="#1f4f46"></circle>
      <text x="${point.x}" y="${point.y + 4}" text-anchor="middle" font-size="12">${node.id}</text>
    </g>`;
  }).join("");
  document.getElementById("view-graph").innerHTML = `
    <h2>Dependency graph</h2>
    <p class="muted">Edges come from observed traces. Click a node to highlight it.</p>
    <svg class="graph" viewBox="0 0 ${width} ${height}">${lines}${circles}</svg>
    <p id="graph-selection" class="muted">No node selected</p>
  `;
}

function renderHistory() {
  const anomalyRows = (state.data.anomalies.anomalies || []).slice().reverse().map((event) => `
    <tr><td>${event.id}</td><td>${event.service}</td><td>${event.signal}</td><td>${event.reason}</td><td>${event.end_time ? "closed" : "open"}</td></tr>
  `).join("") || `<tr><td colspan="5">No anomalies</td></tr>`;
  document.getElementById("view-history").innerHTML = `
    <h2>Anomaly history</h2>
    <table><thead><tr><th>ID</th><th>Service</th><th>Signal</th><th>Reason</th><th>State</th></tr></thead><tbody>${anomalyRows}</tbody></table>
    <h2>Incident history</h2>
    <table><thead><tr><th>ID</th><th>Status</th><th>Services</th><th>Likely cause</th><th>Diagnosis</th></tr></thead><tbody>${incidentRows(state.data.incidents)}</tbody></table>
  `;
}

function show(view) {
  state.view = view;
  document.querySelectorAll(".view").forEach((section) => section.classList.remove("active"));
  document.querySelectorAll(".nav button").forEach((button) => button.classList.toggle("active", button.dataset.view === view));
  const target = view === "detail" ? "view-detail" : `view-${view}`;
  document.getElementById(target).classList.add("active");
}

document.addEventListener("click", async (event) => {
  const view = event.target.dataset.view;
  if (view) show(view);
  if (event.target.dataset.incident) {
    state.incidentId = Number(event.target.dataset.incident);
    show("detail");
    renderDetail();
  }
  if (event.target.dataset.back) show(event.target.dataset.back);
  if (event.target.dataset.ack) {
    await getJson(`/v1/incidents/${event.target.dataset.ack}/acknowledge`, { method: "POST" });
    await load();
    show("detail");
  }
  if (event.target.dataset.resolve) {
    await getJson(`/v1/incidents/${event.target.dataset.resolve}/resolve`, { method: "POST" });
    await load();
    show("detail");
  }
  if (event.target.dataset.approve) {
    await getJson(`/v1/recovery/actions/${event.target.dataset.approve}/approve`, { method: "POST" });
    await load();
    show("recovery");
  }
  if (event.target.dataset.reject) {
    await getJson(`/v1/recovery/actions/${event.target.dataset.reject}/reject`, { method: "POST" });
    await load();
    show("recovery");
  }
  const node = event.target.closest("[data-node]");
  if (node) {
    document.getElementById("graph-selection").textContent = `Selected ${node.dataset.node}`;
  }
});

load().catch((error) => {
  document.getElementById("updated-at").textContent = error.message;
});
setInterval(() => load().catch(() => {}), 3000);
