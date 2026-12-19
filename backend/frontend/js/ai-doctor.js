import {
  api,
  closeModal,
  downloadText,
  escapeHtml,
  openModal,
  showToast,
} from "./api.js";
import { initShell } from "./shell.js";

const urlParams = new URLSearchParams(window.location.search);
const state = {
  filter: "all",
  q: "",
  incidents: [],
  selectedId: urlParams.get("incident") || null,
};

await initShell({
  activePage: "ai-doctor",
  onSearch: (q) => {
    state.q = q;
    loadIncidents();
  },
});

document.querySelectorAll("[data-close-modal]").forEach((btn) => {
  btn.addEventListener("click", () => closeModal(btn.dataset.closeModal));
});
document.querySelectorAll(".op-modal-overlay").forEach((ov) => {
  ov.addEventListener("click", (e) => {
    if (e.target === ov) ov.classList.remove("active");
  });
});

async function loadIncidents() {
  const params = new URLSearchParams();
  if (state.filter !== "all") params.set("filter", state.filter);
  if (state.q.trim()) params.set("q", state.q.trim());

  try {
    const data = await api.get(`/api/ai-doctor/incidents?${params.toString()}`);
    state.incidents = data.incidents || [];
    if (!state.selectedId || !state.incidents.some((i) => i.id === state.selectedId)) {
      state.selectedId = state.incidents[0]?.id || null;
    }
    renderKpis(data.summary || {});
    renderFilters();
    renderQueue();
    renderWorkbench();
  } catch (err) {
    showToast(err.message || "Failed to load AI Doctor incidents", "error");
  }
}

function renderKpis(s) {
  document.getElementById("aiKpiDetected").textContent = String(s.detected_24h ?? 14);
  document.getElementById("aiKpiResolved").textContent = `${s.auto_resolved ?? 11} Auto-Resolved`;
  document.getElementById("aiKpiNeedsReview").textContent = `${s.needs_review ?? 3} Needs Review`;
  document.getElementById("aiKpiMttd").textContent = s.mttd || "1.8s";
  document.getElementById("aiKpiPrevented").textContent = `${s.prevented_alerts_pct ?? 94.2}%`;
  document.getElementById("aiKpiPods").textContent = Number(s.watched_pods ?? 1420).toLocaleString();
  document.getElementById("aiQueueCountLabel").textContent = `${s.active_queue_count ?? state.incidents.length} Active`;
}

function renderFilters() {
  document.querySelectorAll("[data-inc-filter]").forEach((btn) => {
    const active = state.filter === btn.dataset.incFilter;
    btn.className = active
      ? "flex-1 py-1 rounded bg-primary text-on-primary cursor-pointer"
      : "flex-1 py-1 rounded text-text-secondary hover:text-text-primary cursor-pointer";
  });
}

function renderQueue() {
  const list = document.getElementById("aiQueueList");
  if (!state.incidents.length) {
    list.innerHTML = `<div class="p-4 text-center text-[12.5px] text-text-muted">No incidents in queue.</div>`;
    return;
  }

  list.innerHTML = state.incidents.map((inc) => {
    const isSel = inc.id === state.selectedId;
    const badgeCls =
      inc.severity === "critical"
        ? "text-secondary"
        : inc.severity === "auto_fixed" || inc.status === "remediated"
          ? "text-success"
          : "text-text-secondary";
    const badgeLabel =
      inc.status === "remediated"
        ? "AUTO-FIXED"
        : inc.severity === "critical"
          ? "CRITICAL"
          : "WARNING";

    return `
      <button type="button" data-select-inc="${escapeHtml(inc.id)}" class="w-full text-left p-3 bg-background border ${isSel ? "border-primary" : "border-border-subtle hover:border-outline"} rounded-lg space-y-1 cursor-pointer transition-colors">
        <div class="flex items-center justify-between">
          <span class="text-[13.5px] font-semibold text-text-primary">${escapeHtml(inc.title)}</span>
          <span class="font-mono-tech text-[10px] font-semibold ${badgeCls}">${badgeLabel}</span>
        </div>
        <div class="font-mono-tech text-[11.5px] text-text-secondary">${escapeHtml(inc.service)} · ${escapeHtml(inc.detected_ago || "2m ago")}</div>
        <div class="text-[12px] text-text-secondary">${escapeHtml(inc.summary)}</div>
      </button>
    `;
  }).join("");
}

function renderWorkbench() {
  const inc = state.incidents.find((i) => i.id === state.selectedId);
  const snippetBox = document.getElementById("aiSnippetBox");
  if (!inc) {
    document.getElementById("aiRcaSummary").textContent = "Select an incident from the queue or run a cluster scan.";
    snippetBox.innerHTML = "";
    return;
  }

  document.getElementById("aiSnippetService").textContent = inc.service;
  document.getElementById("aiFullLogsLink").href = `logs.html?q=${encodeURIComponent(inc.service)}`;
  snippetBox.innerHTML = (inc.log_snippets || []).map((line) => {
    const lvlCls = line.level === "ERR" || line.level === "CRIT"
      ? "text-rose-400"
      : line.level === "WARN"
        ? "text-amber-300"
        : "text-emerald-300";
    return `<div><span class="text-white/50">${escapeHtml(line.ts)}</span> <span class="${lvlCls}">${escapeHtml(line.level.padEnd(4, " "))}</span> ${escapeHtml(line.msg)}</div>`;
  }).join("");

  document.getElementById("aiWorkbenchBadge").textContent = `${inc.service} · #${inc.id}`;
  document.getElementById("aiRcaSummary").innerHTML = `${escapeHtml(inc.rca_explanation)}`;
  document.getElementById("aiMetricP99").textContent = `P99: ${inc.p99_ms || "418ms"}`;
  document.getElementById("aiMetricErrRate").textContent = `Error Rate: ${inc.error_rate || "4.2%"}`;
  document.getElementById("aiDiffFile").textContent = `# ${inc.config_file || "config/redis-cluster.yaml"}`;
  document.getElementById("aiDiffRemove").textContent = inc.diff_remove || "- max_connections: 250";
  document.getElementById("aiDiffAdd").textContent = inc.diff_add || "+ max_connections: 500";

  const applyBtn = document.getElementById("aiApplyRemedyBtn");
  applyBtn.textContent = inc.status === "remediated" ? "✓ Remedy Applied" : (inc.remedy_label || "Apply Remedy");
  applyBtn.disabled = inc.status === "remediated";

  document.getElementById("aiRollbackPrBtn").textContent = `Rollback ${inc.pr_ref || "PR #892"}`;
  document.getElementById("aiCreateJiraBtn").textContent = inc.jira_key
    ? `Ticket Linked (${inc.jira_key})`
    : "Create Build Ticket";

  const thread = document.getElementById("aiChatThread");
  const history = inc.chat_history || [];
  if (!history.length) {
    thread.classList.add("hidden");
    thread.innerHTML = "";
  } else {
    thread.classList.remove("hidden");
    thread.innerHTML = history.map((m) => `
      <div class="p-3 rounded-lg text-[12.5px] leading-relaxed ${m.role === "user" ? "bg-surface border border-border ml-8" : "bg-background border border-border-subtle mr-4"}">
        <div class="font-mono-tech text-[10px] uppercase text-text-muted mb-1">${m.role === "user" ? "YOU" : "AI LOG DOCTOR"}</div>
        <div>${escapeHtml(m.text)}</div>
      </div>
    `).join("");
    thread.scrollTop = thread.scrollHeight;
  }
}

// ─── Event Listeners ───────────────────────────────────────────

document.getElementById("aiQueueFilters").addEventListener("click", (e) => {
  const btn = e.target.closest("[data-inc-filter]");
  if (!btn) return;
  state.filter = btn.dataset.incFilter;
  loadIncidents();
});

document.getElementById("aiQueueList").addEventListener("click", (e) => {
  const card = e.target.closest("[data-select-inc]");
  if (!card) return;
  state.selectedId = card.dataset.selectInc;
  renderQueue();
  renderWorkbench();
});

document.getElementById("scanClustersBtn").addEventListener("click", async () => {
  try {
    const res = await api.post("/api/ai-doctor/scan", {});
    showToast(res.message || "Cluster scan complete", "success");
    if (res.new_incident?.id) state.selectedId = res.new_incident.id;
    await loadIncidents();
  } catch (err) {
    showToast(err.message, "error");
  }
});

document.getElementById("aiApplyRemedyBtn").addEventListener("click", async () => {
  if (!state.selectedId) return;
  try {
    await api.post(`/api/ai-doctor/incidents/${state.selectedId}/remediate`, {});
    showToast(`Remedy applied for #${state.selectedId}`, "success");
    await loadIncidents();
  } catch (err) {
    showToast(err.message, "error");
  }
});

document.getElementById("aiRollbackPrBtn").addEventListener("click", async () => {
  if (!state.selectedId) return;
  try {
    await api.post(`/api/ai-doctor/incidents/${state.selectedId}/rollback`, {});
    showToast(`Rolled back PR for #${state.selectedId}`, "warning");
    await loadIncidents();
  } catch (err) {
    showToast(err.message, "error");
  }
});

document.getElementById("aiCreateJiraBtn").addEventListener("click", async () => {
  if (!state.selectedId) return;
  try {
    const res = await api.post(`/api/ai-doctor/incidents/${state.selectedId}/create-ticket`, {});
    const key = res.issue?.key || "OPS-435";
    showToast(res.already_existed ? `Already linked to ${key}` : `Created build ticket ${key} in Workflows`, "success");
    await loadIncidents();
  } catch (err) {
    showToast(err.message, "error");
  }
});

document.getElementById("aiChatForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  if (!state.selectedId) return;
  const input = document.getElementById("aiChatInput");
  const msg = input.value.trim();
  if (!msg) return;
  input.value = "";
  try {
    await api.post(`/api/ai-doctor/incidents/${state.selectedId}/chat`, { message: msg });
    await loadIncidents();
  } catch (err) {
    showToast(err.message, "error");
  }
});

document.getElementById("exportRcaBtn").addEventListener("click", async () => {
  if (!state.selectedId) return;
  try {
    const md = await api.get(`/api/ai-doctor/incidents/${state.selectedId}/export`);
    downloadText(`xenon-rca-${state.selectedId}.md`, md, "text/markdown");
    showToast(`Exported xenon-rca-${state.selectedId}.md`, "success");
  } catch (err) {
    showToast(err.message, "error");
  }
});

document.getElementById("openAlertRulesBtn").addEventListener("click", async () => {
  try {
    const rules = await api.get("/api/ai-doctor/alert-rules");
    document.getElementById("ruleAutoUat").checked = !!rules.ai_auto_remediate_uat;
    document.getElementById("ruleProdApproval").checked = !!rules.ai_require_prod_approval;
    document.getElementById("ruleSlackAlerts").checked = !!rules.ai_slack_critical_alerts;
    document.getElementById("ruleConfidence").value = rules.ai_confidence_threshold ?? 90;
  } catch { /* defaults ok */ }
  openModal("alertRulesModal");
});

document.getElementById("alertRulesForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    await api.put("/api/ai-doctor/alert-rules", {
      ai_auto_remediate_uat: document.getElementById("ruleAutoUat").checked,
      ai_require_prod_approval: document.getElementById("ruleProdApproval").checked,
      ai_slack_critical_alerts: document.getElementById("ruleSlackAlerts").checked,
      ai_confidence_threshold: Number(document.getElementById("ruleConfidence").value || 90),
    });
    closeModal("alertRulesModal");
    showToast("AI Sentinel alert rules saved", "success");
  } catch (err) {
    showToast(err.message, "error");
  }
});

loadIncidents();
