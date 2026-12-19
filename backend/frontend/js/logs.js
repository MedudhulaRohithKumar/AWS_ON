import {
  api,
  closeModal,
  downloadText,
  escapeHtml,
  hasPermission,
  openModal,
  showToast,
} from "./api.js";
import { initShell } from "./shell.js";

const urlParams = new URLSearchParams(window.location.search);
const state = {
  q: urlParams.get("q") || "",
  level: "ALL",
  bucket: null,
  liveTail: true,
  logs: [],
  expandedId: null,
};

await initShell({
  activePage: "logs",
  onSearch: (q) => {
    state.q = q;
    document.getElementById("logsQueryInput").value = q;
    loadLogs();
  },
});

if (hasPermission("logs.manage")) {
  document.getElementById("openInjectLogBtn")?.classList.remove("hidden");
} else {
  document.getElementById("clearLogsBtn")?.classList.add("hidden");
}
document.querySelectorAll("[data-close-modal='injectLogModal']").forEach((btn) => {
  btn.addEventListener("click", () => closeModal("injectLogModal"));
});
document.getElementById("injectLogModal")?.addEventListener("click", (e) => {
  if (e.target.id === "injectLogModal") closeModal("injectLogModal");
});

if (state.q) {
  document.getElementById("logsQueryInput").value = state.q;
} else {
  // Display the signature Stitch query in input when idle, while initial stream shows full recent logs
  document.getElementById("logsQueryInput").value =
    'service="uat-payment-gateway-03" AND level in ["error", "warn"] AND message: "connection timeout"';
}

function updateBucketChip() {
  const btn = document.getElementById("logsBucketClearBtn");
  if (!btn) return;
  if (state.bucket !== null && state.bucket !== undefined) {
    btn.textContent = `Bucket #${state.bucket + 1} ×`;
    btn.classList.remove("hidden");
  } else {
    btn.classList.add("hidden");
  }
}

async function loadLogs() {
  const params = new URLSearchParams();
  if (state.q.trim()) params.set("q", state.q.trim());
  if (state.level !== "ALL") params.set("level", state.level);
  if (state.bucket !== null && state.bucket !== undefined) params.set("bucket", String(state.bucket));
  updateBucketChip();

  try {
    const data = await api.get(`/api/logs?${params.toString()}`);
    state.logs = data.logs || [];
    document.getElementById("logsQueryTiming").textContent = `${data.query_ms ?? 14}ms query`;
    document.getElementById("logsStreamRate").textContent = `STREAMING ${data.lines_per_sec ?? 482} LINES/SEC`;
    document.getElementById("logsSpikeBanner").textContent = data.spike_banner || "10:42 UTC: +340% Spike";
    renderCounts(data.counts || {});
    renderHistogram(data.histogram || []);
    renderLogsTable(state.logs);
  } catch (err) {
    showToast(err.message || "Failed to load logs", "error");
  }
}

function renderCounts(c) {
  const pills = document.getElementById("severityCountPills");
  const allCount = Number(c.all ?? 12480).toLocaleString();
  const btns = [
    { sev: "ALL", label: `ALL ${allCount}`, activeCls: "bg-primary text-on-primary", baseCls: "bg-background border border-border text-text-secondary" },
    { sev: "CRIT", label: `CRIT ${c.crit ?? 14}`, activeCls: "bg-secondary text-on-primary", baseCls: "bg-secondary text-on-primary" },
    { sev: "ERR", label: `ERR ${c.err ?? 86}`, activeCls: "bg-secondary text-on-primary", baseCls: "bg-secondary/10 text-secondary" },
    { sev: "WARN", label: `WARN ${c.warn ?? 342}`, activeCls: "bg-primary text-on-primary", baseCls: "bg-background border border-border text-text-secondary" },
  ];
  pills.innerHTML = btns.map((b) => {
    const isAct = state.level === b.sev;
    const cls = isAct ? b.activeCls : b.baseCls;
    return `<button type="button" data-sev="${b.sev}" class="px-2 py-0.5 rounded ${cls} cursor-pointer">${escapeHtml(b.label)}</button>`;
  }).join("");
}

function renderHistogram(buckets) {
  const container = document.getElementById("logsHistogram");
  if (!buckets.length) return;
  container.innerHTML = buckets.map((b) => {
    let colorCls = "bg-primary/25";
    if (b.is_peak) colorCls = "bg-secondary";
    else if (b.is_spike && b.index === 10) colorCls = "bg-secondary/60";
    else if (b.is_spike && b.index === 12) colorCls = "bg-secondary/50";
    else if (b.index === 9) colorCls = "bg-primary/35";
    else if (b.index === 13) colorCls = "bg-primary/30";
    const activeCls = state.bucket === b.index ? "ring-2 ring-accent ring-offset-1" : "";

    return `<div data-bucket-idx="${Number(b.index)}" class="flex-1 ${colorCls} ${activeCls} rounded-sm cursor-pointer hover:opacity-80 transition-opacity" style="height:${Number(b.height_pct)}%" title="${escapeHtml(b.label)} (click to filter)"></div>`;
  }).join("");
}

function renderLogsTable(logs) {
  const body = document.getElementById("logsTableBody");
  if (!logs.length) {
    body.innerHTML = `<div class="px-4 py-8 text-center text-text-muted">No log lines match your query. Click <strong>reset</strong> to clear filters.</div>`;
    return;
  }

  body.innerHTML = logs.map((l) => {
    const lvl = (l.level || "INFO").toUpperCase();
    const lvlCls = lvl === "ERR" || lvl === "CRIT"
      ? "text-secondary font-semibold"
      : lvl === "WARN"
        ? "text-amber-600 font-semibold"
        : "text-success font-semibold";
    const isExpanded = state.expandedId === l.id;

    return `
      <div>
        <div data-log-id="${escapeHtml(l.id)}" class="px-4 py-2.5 flex items-start gap-4 hover:bg-background cursor-pointer">
          <span class="text-text-muted shrink-0">${escapeHtml(l.timestamp)}</span>
          <span class="${lvlCls} shrink-0 w-10">${escapeHtml(lvl)}</span>
          <span class="text-text-secondary shrink-0 w-44 truncate">${escapeHtml(l.service)}</span>
          <span class="text-text-primary flex-1">${escapeHtml(l.message)}</span>
        </div>
        ${isExpanded ? `
          <div class="px-4 py-3 bg-background border-t border-border-subtle text-[11.5px] text-text-secondary flex flex-wrap gap-5">
            <span><strong>trace_id:</strong> ${escapeHtml(l.trace_id)}</span>
            <span><strong>pod:</strong> ${escapeHtml(l.pod)}</span>
            <span><strong>http.status:</strong> ${Number(l.http_status || 200)}</span>
            <span><strong>duration:</strong> ${Number(l.duration_ms || 0)}ms</span>
            <span><strong>branch:</strong> ${escapeHtml(l.branch || "main")}</span>
          </div>
        ` : ""}
      </div>
    `;
  }).join("");
}

// ─── Event Listeners ───────────────────────────────────────────

document.getElementById("logsQueryForm").addEventListener("submit", (e) => {
  e.preventDefault();
  state.q = document.getElementById("logsQueryInput").value.trim();
  loadLogs();
});

document.getElementById("quickFilterChips").addEventListener("click", (e) => {
  const btn = e.target.closest("[data-token]");
  if (!btn) return;
  const tok = btn.dataset.token;
  if (tok === "__RESET__") {
    state.q = "";
    state.level = "ALL";
    state.bucket = null;
    document.getElementById("logsQueryInput").value = "";
  } else {
    state.q = tok;
    document.getElementById("logsQueryInput").value = tok;
  }
  loadLogs();
});

document.getElementById("logsBucketClearBtn")?.addEventListener("click", () => {
  state.bucket = null;
  loadLogs();
});

document.getElementById("logsHistogram").addEventListener("click", (e) => {
  const bar = e.target.closest("[data-bucket-idx]");
  if (!bar) return;
  const idx = Number(bar.dataset.bucketIdx);
  state.bucket = state.bucket === idx ? null : idx;
  loadLogs();
});

document.getElementById("severityCountPills").addEventListener("click", (e) => {
  const btn = e.target.closest("[data-sev]");
  if (!btn) return;
  state.level = btn.dataset.sev;
  loadLogs();
});

document.getElementById("logsTableBody").addEventListener("click", (e) => {
  const row = e.target.closest("[data-log-id]");
  if (!row) return;
  state.expandedId = state.expandedId === row.dataset.logId ? null : row.dataset.logId;
  renderLogsTable(state.logs);
});

async function escalateToAiDoctor() {
  try {
    const firstErr = state.logs.find((l) => l.level === "ERR" || l.level === "CRIT") || state.logs[0];
    const inc = await api.post("/api/ai-doctor/analyze-logs", {
      query: state.q,
      service: firstErr?.service || "uat-payment-gateway-03",
      log_ids: state.logs.slice(0, 5).map((l) => l.id),
    });
    window.location.href = `ai-doctor.html?incident=${encodeURIComponent(inc.id)}`;
  } catch (err) {
    showToast(err.message, "error");
  }
}

document.getElementById("sendToAiDoctorBtn").addEventListener("click", escalateToAiDoctor);
document.getElementById("histogramDiagnoseBtn").addEventListener("click", escalateToAiDoctor);

function buildExportParams() {
  const p = new URLSearchParams();
  if (state.q.trim()) p.set("q", state.q.trim());
  if (state.level !== "ALL") p.set("level", state.level);
  if (state.bucket !== null && state.bucket !== undefined) p.set("bucket", String(state.bucket));
  return p;
}

document.getElementById("exportLogsBtn").addEventListener("click", async () => {
  try {
    const qs = buildExportParams().toString();
    const text = await api.get(`/api/logs/export${qs ? `?${qs}` : ""}`);
    downloadText("xenon-logs.log", text, "text/plain");
    showToast("Exported xenon-logs.log", "success");
  } catch (err) {
    showToast(err.message, "error");
  }
});

document.getElementById("exportLogsJsonBtn")?.addEventListener("click", async () => {
  try {
    const p = buildExportParams();
    p.set("format", "json");
    const data = await api.get(`/api/logs/export?${p.toString()}`);
    downloadText("xenon-logs.json", JSON.stringify(data, null, 2), "application/json");
    showToast("Exported xenon-logs.json", "success");
  } catch (err) {
    showToast(err.message, "error");
  }
});

document.getElementById("openInjectLogBtn")?.addEventListener("click", () => {
  openModal("injectLogModal");
  document.getElementById("injMessage")?.focus();
});

document.getElementById("injectLogForm")?.addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    await api.post("/api/logs", {
      simulate: false,
      level: document.getElementById("injLevel").value,
      service: document.getElementById("injService").value.trim() || "uat-api-core",
      message: document.getElementById("injMessage").value.trim(),
    });
    document.getElementById("injMessage").value = "";
    closeModal("injectLogModal");
    showToast("Structured log event ingested", "success");
    await loadLogs();
  } catch (err) {
    showToast(err.message, "error");
  }
});

document.getElementById("clearLogsBtn").addEventListener("click", async () => {
  try {
    await api.delete("/api/logs");
    state.logs = [];
    renderLogsTable([]);
    showToast("Log buffer cleared", "info");
  } catch (err) {
    showToast(err.message, "error");
  }
});

// Live Tail toggle & periodic simulated event stream
let tailTimer = null;

function startLiveTail() {
  stopLiveTail();
  tailTimer = setInterval(async () => {
    if (!state.liveTail) return;
    try {
      await api.post("/api/logs", { simulate: true });
      await loadLogs();
    } catch { /* ignore */ }
  }, 6000);
}

function stopLiveTail() {
  if (tailTimer) {
    clearInterval(tailTimer);
    tailTimer = null;
  }
}

document.getElementById("liveTailToggleBtn").addEventListener("click", () => {
  state.liveTail = !state.liveTail;
  document.getElementById("liveTailDot").className = `w-2 h-2 rounded-full ${state.liveTail ? "bg-success" : "bg-text-muted"}`;
  document.getElementById("liveTailText").textContent = state.liveTail ? "Live Tail: Active" : "Live Tail: Paused";
  if (state.liveTail) startLiveTail();
  else stopLiveTail();
});

loadLogs();
startLiveTail();

// ─── Application-wise ELK Redirect Hub ──────────────────────────────────────
let elkLinks = [];

async function loadElkLinks() {
  const grid = document.getElementById("elkLinksGrid");
  if (!grid) return;
  try {
    const res = await api.get("/api/logs/elk-links");
    elkLinks = res.links || [];
    if (!elkLinks.length) {
      grid.innerHTML = `<div class="col-span-full text-[13px] text-text-muted py-4">No ELK URLs configured yet. Click "+ Add ELK URL" to register an app.</div>`;
      return;
    }
    grid.innerHTML = elkLinks.map((l) => {
      const envCls = l.environment === "PROD"
        ? "bg-secondary/10 text-secondary"
        : (l.environment === "UAT" ? "bg-primary/10 text-text-primary" : "bg-accent/10 text-accent");
      return `
        <div class="bg-background border border-border rounded-xl p-4 flex flex-col justify-between gap-3">
          <div>
            <div class="flex items-center justify-between gap-2">
              <span class="font-display font-semibold text-[15px] text-text-primary truncate">${escapeHtml(l.app_name)}</span>
              <span class="font-mono-tech text-[10px] font-semibold px-2 py-0.5 rounded ${envCls}">${escapeHtml(l.environment)}</span>
            </div>
            <div class="font-mono-tech text-[11px] text-text-muted mt-1 truncate">${escapeHtml(l.index_pattern || "—")}</div>
            ${l.description ? `<p class="text-[12px] text-text-secondary mt-1.5 line-clamp-2">${escapeHtml(l.description)}</p>` : ""}
          </div>
          <div class="flex items-center justify-between gap-2 pt-2 border-t border-border-subtle">
            <a href="${escapeHtml(l.elk_url)}" target="_blank" rel="noopener noreferrer" class="px-3 py-1.5 bg-primary hover:bg-primary-hover text-on-primary rounded-lg text-[12px] font-semibold inline-flex items-center gap-1">
              <span>Open in ELK</span>
              <span class="material-symbols-outlined text-[14px]">open_in_new</span>
            </a>
            <div class="flex items-center gap-2 text-[11.5px] font-mono-tech">
              <button type="button" data-edit-elk="${escapeHtml(l.id)}" class="text-text-secondary hover:text-text-primary cursor-pointer">Edit</button>
              <button type="button" data-del-elk="${escapeHtml(l.id)}" class="text-secondary hover:underline cursor-pointer">Del</button>
            </div>
          </div>
        </div>
      `;
    }).join("");

    grid.querySelectorAll("[data-edit-elk]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const l = elkLinks.find((x) => x.id === btn.dataset.editElk);
        if (!l) return;
        document.getElementById("elkModalTitle").textContent = "Edit Application ELK URL";
        document.getElementById("elkEditId").value = l.id;
        document.getElementById("elkAppName").value = l.app_name;
        document.getElementById("elkEnv").value = l.environment;
        document.getElementById("elkUrl").value = l.elk_url;
        document.getElementById("elkIndex").value = l.index_pattern || "";
        document.getElementById("elkDesc").value = l.description || "";
        openModal("elkLinkModal");
      });
    });

    grid.querySelectorAll("[data-del-elk]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          await api.delete(`/api/logs/elk-links/${encodeURIComponent(btn.dataset.delElk)}`);
          showToast("Removed ELK link", "success");
          loadElkLinks();
        } catch (err) { showToast(err.message, "error"); }
      });
    });
  } catch (err) {
    showToast(err.message || "Failed to load ELK URLs", "error");
  }
}

document.getElementById("openAddElkBtn")?.addEventListener("click", () => {
  document.getElementById("elkModalTitle").textContent = "Add Application ELK URL";
  document.getElementById("elkEditId").value = "";
  document.getElementById("elkLinkForm").reset();
  openModal("elkLinkModal");
});
document.querySelectorAll("[data-close-modal='elkLinkModal']").forEach((btn) => {
  btn.addEventListener("click", () => closeModal("elkLinkModal"));
});
document.getElementById("elkLinkForm")?.addEventListener("submit", async (e) => {
  e.preventDefault();
  const editId = document.getElementById("elkEditId").value.trim();
  const payload = {
    app_name: document.getElementById("elkAppName").value.trim(),
    environment: document.getElementById("elkEnv").value,
    elk_url: document.getElementById("elkUrl").value.trim(),
    index_pattern: document.getElementById("elkIndex").value.trim(),
    description: document.getElementById("elkDesc").value.trim(),
  };
  try {
    if (editId) {
      await api.put(`/api/logs/elk-links/${encodeURIComponent(editId)}`, payload);
      showToast("Updated ELK link", "success");
    } else {
      await api.post("/api/logs/elk-links", payload);
      showToast("Added ELK link!", "success");
    }
    closeModal("elkLinkModal");
    loadElkLinks();
  } catch (err) { showToast(err.message, "error"); }
});

loadElkLinks();
