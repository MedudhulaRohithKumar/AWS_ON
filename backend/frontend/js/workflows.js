import { api, closeModal, escapeHtml, openModal, relativeTime, showToast } from "./api.js";
import { initShell } from "./shell.js";

const state = { team: "ALL", q: new URLSearchParams(window.location.search).get("q") || "", issues: [], canApprove: false, teams: [] };

await initShell({
  activePage: "workflows",
  onSearch: (q) => { state.q = q; loadWorkflows(); },
});

document.querySelectorAll("[data-close-modal]").forEach((btn) => {
  btn.addEventListener("click", () => closeModal(btn.dataset.closeModal));
});
document.getElementById("tkRequiresDb").addEventListener("change", (e) => {
  document.getElementById("tkDbNotesWrap").classList.toggle("hidden", !e.target.checked);
});
document.getElementById("wfOpenCreateBtn").addEventListener("click", () => openModal("wfCreateModal"));

const TEAM_STYLE = {
  DEV: "bg-accent/10 text-accent",
  QA: "bg-success/10 text-success",
  DB: "bg-amber-100 text-amber-800",
  DEVOPS: "bg-surface-container text-text-primary",
  AI: "bg-purple-100 text-purple-800",
  CYBER_SECURITY: "bg-secondary/10 text-secondary",
};

const TEAM_LABEL = {
  DEV: "Dev",
  QA: "QA",
  DB: "DB",
  DEVOPS: "DevOps",
  AI: "AI",
  CYBER_SECURITY: "Cyber Sec",
};

async function loadWorkflows() {
  try {
    const params = new URLSearchParams();
    if (state.team !== "ALL") params.set("team", state.team);
    if (state.q) params.set("q", state.q);
    const res = await api.get(`/api/workflows?${params.toString()}`);
    state.issues = res.issues || [];
    state.canApprove = !!res.can_approve;
    state.teams = res.teams || [];

    document.getElementById("wfCycleName").textContent = (res.sprint?.name || "RELEASE 24-B").toUpperCase();
    document.getElementById("wfStatTotal").textContent = res.team_counts?.ALL ?? state.issues.length;
    document.getElementById("wfStatDbGates").textContent = res.summary?.pending_db_gates ?? 0;
    document.getElementById("wfStatMerged").textContent = res.summary?.merged_count ?? 0;
    document.getElementById("wfStatSandboxes").textContent = res.summary?.active_uat_sandboxes ?? 0;

    renderTeamFilters(res.team_counts || {});
    renderTickets();
  } catch (err) {
    showToast(err.message || "Failed to load team workflows", "error");
  }
}

function renderTeamFilters(counts) {
  const pills = [{ id: "ALL", label: "All Teams" }, ...state.teams];
  const el = document.getElementById("wfTeamFilters");
  el.innerHTML = pills.map((p) => {
    const act = state.team === p.id;
    return `<button type="button" data-team="${escapeHtml(p.id)}" class="px-3.5 py-1.5 rounded-full text-[12.5px] font-medium cursor-pointer transition-colors ${act ? "bg-primary text-on-primary" : "bg-surface border border-border text-text-secondary hover:text-text-primary"}">${escapeHtml(p.label)} <span class="font-mono-tech text-[11px] opacity-75">(${counts[p.id] ?? 0})</span></button>`;
  }).join("");
  el.querySelectorAll("[data-team]").forEach((btn) => {
    btn.addEventListener("click", () => { state.team = btn.dataset.team; loadWorkflows(); });
  });
}

function renderTickets() {
  const host = document.getElementById("wfTicketsList");
  if (!state.issues.length) {
    host.innerHTML = `<div class="col-span-full bg-surface border border-border rounded-xl p-10 text-center text-[13.5px] text-text-muted">No tickets found for this team filter.</div>`;
    return;
  }

  host.innerHTML = state.issues.map((t) => {
    const dbBlocked = t.requires_db_change && t.db_change_status !== "completed";
    const tCls = TEAM_STYLE[t.team] || TEAM_STYLE.DEV;
    const isDone = t.status === "done";
    const commentCount = (t.comments || []).length;
    return `
      <div class="bg-surface border border-border rounded-xl p-5 flex flex-col justify-between gap-3 hover:border-outline transition-colors">
        <div class="space-y-2">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div class="flex flex-wrap items-center gap-1.5">
              <span class="font-mono-tech text-[12px] font-bold text-text-primary">${escapeHtml(t.key)}</span>
              <span class="font-mono-tech text-[10px] font-semibold px-2 py-0.5 rounded ${tCls}">${escapeHtml(TEAM_LABEL[t.team] || t.team)}</span>
              <span class="font-mono-tech text-[10px] px-2 py-0.5 rounded bg-background border border-border text-text-secondary">${escapeHtml(t.priority || "P2")}</span>
            </div>
            ${dbBlocked ? `<span class="font-mono-tech text-[10px] font-semibold px-2 py-0.5 rounded bg-amber-100 text-amber-800">DB GATE FIRST</span>` : (isDone ? `<span class="font-mono-tech text-[10px] font-semibold px-2 py-0.5 rounded bg-success/10 text-success">DEPLOYED</span>` : `<span class="font-mono-tech text-[10px] font-semibold px-2 py-0.5 rounded bg-accent/10 text-accent">${escapeHtml(String(t.status || "open").replace(/_/g, " ").toUpperCase())}</span>`)}
          </div>
          <h3 class="font-display text-[16px] font-semibold text-text-primary">${escapeHtml(t.title)}</h3>
          <div class="font-mono-tech text-[11px] text-text-secondary truncate">
            ${escapeHtml(t.repo_name || "xenon-payments-api")} · ${escapeHtml(t.branch || "main")} · Build: <strong class="text-text-primary">${escapeHtml(t.build_status || "NOT_STARTED")}</strong>
          </div>
        </div>
        <div class="flex items-center justify-between gap-2 pt-3 border-t border-border-subtle">
          <span class="font-mono-tech text-[11px] text-text-muted">💬 ${commentCount} team msg${commentCount === 1 ? "" : "s"} · ${escapeHtml(t.assignee || "Unassigned")}</span>
          <button type="button" data-open-ticket="${escapeHtml(t.key)}" class="px-3 py-1.5 bg-background hover:bg-surface-container border border-border rounded-lg text-[12px] font-semibold cursor-pointer">Open Thread &amp; Gates →</button>
        </div>
      </div>
    `;
  }).join("");

  host.querySelectorAll("[data-open-ticket]").forEach((btn) => {
    btn.addEventListener("click", () => openTicketDetail(btn.dataset.openTicket));
  });
}

function openTicketDetail(key) {
  const t = state.issues.find((x) => x.key === key || x.id === key);
  if (!t) return;
  const dbBlocked = t.requires_db_change && t.db_change_status !== "completed";

  document.getElementById("dtKicker").textContent = `${t.key} · ${TEAM_LABEL[t.team] || t.team} · ${t.repo_name || ""} (${t.branch || "main"})`;
  document.getElementById("dtTitle").textContent = t.title;

  const commentsHtml = (t.comments || []).map((c) => `
    <div class="bg-background border border-border rounded-lg p-3">
      <div class="flex items-center justify-between text-[11px] font-mono-tech mb-1">
        <span class="inline-flex items-center gap-1.5">
          <span class="font-semibold px-1.5 py-0.5 rounded ${TEAM_STYLE[c.team] || TEAM_STYLE.DEV}">${escapeHtml(TEAM_LABEL[c.team] || c.team)}</span>
          <span class="font-semibold text-text-primary">@${escapeHtml(c.author)}</span>
        </span>
        <span class="text-text-muted">${relativeTime(c.created_at)}</span>
      </div>
      <div class="text-[13px] text-text-primary">${escapeHtml(c.text)}</div>
    </div>
  `).join("") || `<div class="text-[12.5px] text-text-muted">No team messages yet. Start the thread below.</div>`;

  document.getElementById("dtBody").innerHTML = `
    <p class="text-[13px] text-text-secondary">${escapeHtml(t.description || "")}</p>
    <div class="bg-background border border-border rounded-xl p-4 space-y-3">
      <div class="font-mono-tech text-[10.5px] uppercase text-text-muted font-semibold">RELEASE GATES</div>
      <div class="flex flex-wrap items-center gap-2">
        ${t.requires_db_change ? `
          <span class="font-mono-tech text-[11px] font-semibold px-2.5 py-1 rounded ${dbBlocked ? "bg-amber-100 text-amber-800" : "bg-success/10 text-success"}">
            DB Change: ${dbBlocked ? "PENDING (blocks approval)" : "COMPLETED ✓"}
          </span>
          ${dbBlocked ? `<button type="button" id="dtDbDoneBtn" class="px-3 py-1.5 bg-amber-600 hover:bg-amber-700 text-white rounded-lg text-[12px] font-semibold cursor-pointer">Mark DB Changes Done</button>` : ""}
        ` : `<span class="font-mono-tech text-[11px] px-2.5 py-1 rounded bg-surface border border-border text-text-secondary">No DB Change Required</span>`}
        ${state.canApprove && t.status !== "done" ? `<button type="button" id="dtApproveBuildBtn" ${dbBlocked ? "disabled" : ""} class="px-3.5 py-1.5 ${dbBlocked ? "bg-surface-container text-text-muted cursor-not-allowed" : "bg-success hover:opacity-90 text-white cursor-pointer"} rounded-lg text-[12px] font-semibold">Accept &amp; Trigger Build</button>` : ""}
        ${t.status === "building" ? `
          <button type="button" id="dtBuildOkBtn" class="px-3 py-1.5 bg-primary text-on-primary rounded-lg text-[12px] font-medium cursor-pointer">Mark Build Success &amp; Email</button>
          <button type="button" id="dtBuildFailBtn" class="px-3 py-1.5 bg-secondary text-white rounded-lg text-[12px] font-medium cursor-pointer">Mark Failed &amp; Email</button>
        ` : ""}
      </div>
      ${t.db_change_notes ? `<div class="text-[12px] font-mono-tech text-amber-800">DB Note: ${escapeHtml(t.db_change_notes)}</div>` : ""}
      <div class="text-[11.5px] font-mono-tech text-text-muted">Pipeline: <strong class="text-text-primary">${escapeHtml(t.codepipeline_name || "N/A")}</strong> · Build Status: <strong class="text-text-primary">${escapeHtml(t.build_status || "NOT_STARTED")}</strong></div>
    </div>

    <div class="space-y-2.5">
      <div class="font-mono-tech text-[10.5px] uppercase text-text-muted font-semibold">6-TEAM COMMUNICATION THREAD</div>
      <div class="space-y-2 max-h-56 overflow-y-auto">${commentsHtml}</div>
      <form id="dtCommentForm" class="flex flex-col sm:flex-row gap-2 pt-2">
        <select id="dtCommentTeam" class="bg-background border border-border rounded-lg px-2.5 py-2 text-[12.5px] font-medium">
          <option value="DEV">Dev</option>
          <option value="QA">QA</option>
          <option value="DB">DB</option>
          <option value="DEVOPS">DevOps</option>
          <option value="AI">AI</option>
          <option value="CYBER_SECURITY">Cyber Sec</option>
        </select>
        <input id="dtCommentText" required placeholder="Post an update for the other teams..." class="flex-1 bg-background border border-border rounded-lg px-3 py-2 text-[13px]" />
        <button type="submit" class="px-4 py-2 bg-primary text-on-primary rounded-lg text-[12.5px] font-semibold cursor-pointer">Send</button>
      </form>
    </div>
  `;

  openModal("wfDetailModal");

  document.getElementById("dtDbDoneBtn")?.addEventListener("click", async () => {
    try {
      await api.post(`/api/workflows/issues/${encodeURIComponent(t.key)}/db-complete`, { comment: "DB changes applied & verified." });
      showToast("DB gate passed! Build approvers unlocked & emailed.", "success");
      await loadWorkflows();
      openTicketDetail(t.key);
    } catch (err) { showToast(err.message, "error"); }
  });

  document.getElementById("dtApproveBuildBtn")?.addEventListener("click", async () => {
    try {
      await api.post(`/api/workflows/issues/${encodeURIComponent(t.key)}/approve-build`, { comment: "Approved! Build triggered.", team: "DEVOPS" });
      showToast("Build triggered & configured emails notified!", "success");
      await loadWorkflows();
      openTicketDetail(t.key);
    } catch (err) { showToast(err.message, "error"); }
  });

  document.getElementById("dtBuildOkBtn")?.addEventListener("click", async () => {
    try {
      await api.post(`/api/workflows/issues/${encodeURIComponent(t.key)}/build-result`, { result: "SUCCESS", summary: "Deployment succeeded and smoke tests passed." });
      showToast("Build marked SUCCESS & mailed to all configured teams!", "success");
      await loadWorkflows();
      openTicketDetail(t.key);
    } catch (err) { showToast(err.message, "error"); }
  });

  document.getElementById("dtBuildFailBtn")?.addEventListener("click", async () => {
    try {
      await api.post(`/api/workflows/issues/${encodeURIComponent(t.key)}/build-result`, { result: "FAILED", summary: "Build failed — check Logs & ELK." });
      showToast("Build marked FAILED & mailed to all configured teams.", "info");
      await loadWorkflows();
      openTicketDetail(t.key);
    } catch (err) { showToast(err.message, "error"); }
  });

  document.getElementById("dtCommentForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await api.post(`/api/workflows/issues/${encodeURIComponent(t.key)}/comments`, {
        team: document.getElementById("dtCommentTeam").value,
        text: document.getElementById("dtCommentText").value.trim(),
      });
      await loadWorkflows();
      openTicketDetail(t.key);
    } catch (err) { showToast(err.message, "error"); }
  });
}

document.getElementById("wfCreateForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    await api.post("/api/workflows/issues", {
      title: document.getElementById("tkTitle").value.trim(),
      team: document.getElementById("tkTeam").value,
      priority: document.getElementById("tkPriority").value,
      repo_name: document.getElementById("tkRepo").value.trim(),
      branch: document.getElementById("tkBranch").value.trim(),
      codepipeline_name: document.getElementById("tkPipeline").value.trim(),
      description: document.getElementById("tkDesc").value.trim(),
      requires_db_change: document.getElementById("tkRequiresDb").checked,
      db_change_notes: document.getElementById("tkDbNotes").value.trim(),
    });
    closeModal("wfCreateModal");
    e.target.reset();
    document.getElementById("tkDbNotesWrap").classList.add("hidden");
    showToast("Build ticket created & teams notified!", "success");
    loadWorkflows();
  } catch (err) { showToast(err.message, "error"); }
});

document.getElementById("wfBatchSandboxBtn").addEventListener("click", async () => {
  try {
    const res = await api.post("/api/workflows/batch-sandbox", {});
    showToast(res.message || "Linked sandboxes checked", "success");
  } catch (err) { showToast(err.message, "error"); }
});

loadWorkflows();
