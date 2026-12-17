import {
  api,
  closeModal,
  escapeHtml,
  getUser,
  openModal,
  relativeTime,
  showToast,
} from "./api.js";
import { initShell } from "./shell.js";

const urlParams = new URLSearchParams(window.location.search);
const state = {
  epic: "ALL",
  q: urlParams.get("q") || "",
  issues: [],
};

const COLUMNS = [
  { key: "ready", title: "READY FOR DEV" },
  { key: "in_dev", title: "IN ACTIVE DEV" },
  { key: "uat", title: "UAT & STAGING" },
  { key: "done", title: "DONE / DEPLOYED" },
];

await initShell({
  activePage: "workflows",
  onSearch: (q) => {
    state.q = q;
    loadWorkflows();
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

async function loadWorkflows() {
  const params = new URLSearchParams();
  if (state.epic !== "ALL") params.set("epic", state.epic);
  if (state.q.trim()) params.set("q", state.q.trim());

  try {
    const data = await api.get(`/api/workflows?${params.toString()}`);
    state.issues = data.issues || [];
    renderSprintMeta(data.sprint || {}, data.summary || {});
    renderEpics(data.epic_counts || {});
    renderKanban(state.issues);
  } catch (err) {
    showToast(err.message || "Failed to load workflows", "error");
  }
}

function renderSprintMeta(sprint, summary) {
  document.getElementById("wfSprintSub").textContent = `${(sprint.name || "SPRINT 24-B").toUpperCase()} (${sprint.days_left ?? 4} DAYS LEFT)`;
  const syncedText = sprint.last_synced_at ? relativeTime(sprint.last_synced_at).toUpperCase() : "3S AGO";
  document.getElementById("wfSyncStatus").textContent = `JIRA CLOUD SYNCED ${syncedText}`;

  document.getElementById("wfKpiPts").innerHTML = `${sprint.completed_points ?? 34} / ${sprint.target_points ?? 48} <span class="text-[13px] text-text-secondary font-normal">pts</span>`;
  document.getElementById("wfKpiPct").textContent = `${sprint.pct_done ?? 71}% DONE`;
  document.getElementById("wfKpiBar").style.width = `${sprint.pct_done ?? 71}%`;

  document.getElementById("wfKpiSandboxes").innerHTML = `${summary.active_uat_sandboxes ?? 6} <span class="text-[13px] text-text-secondary font-normal">Active UAT</span>`;
  document.getElementById("wfKpiMerged").textContent = `${summary.merged_count ?? 8} Merged`;
  document.getElementById("wfKpiCanary").textContent = `${summary.in_canary_count ?? 2} IN CANARY`;
  const blockers = summary.ai_qa_blockers ?? 1;
  document.getElementById("wfKpiBlockers").textContent = `${blockers} Blocked`;
}

function renderEpics(counts) {
  const labels = {
    "ALL": `ALL EPICS (${counts.ALL ?? 0})`,
    "FRONTEND FLOW": `FRONTEND FLOW (${counts["FRONTEND FLOW"] ?? 0})`,
    "CORE API": `CORE API (${counts["CORE API"] ?? 0})`,
    "FINOPS / INFRA": `FINOPS / INFRA (${counts["FINOPS / INFRA"] ?? 0})`,
    "AI SENTINEL": `AI SENTINEL (${counts["AI SENTINEL"] ?? 0})`,
  };
  document.querySelectorAll("[data-epic]").forEach((btn) => {
    const ep = btn.dataset.epic;
    btn.textContent = labels[ep] || ep;
    const active = state.epic === ep;
    btn.className = active
      ? "px-3 py-1 rounded-full bg-primary text-on-primary font-medium cursor-pointer"
      : "px-3 py-1 rounded-full bg-surface border border-border text-text-secondary hover:text-text-primary cursor-pointer";
  });
}

function renderCard(iss) {
  const col = iss.status;
  if (col === "ready") {
    const isHigh = iss.priority.includes("HIGH");
    const isUnassigned = !iss.assignee || iss.assignee === "Unassigned";
    return `
      <div draggable="true" data-issue-id="${escapeHtml(iss.id)}" class="kanban-card bg-background border border-border-subtle rounded-lg p-3 space-y-2 hover:border-outline transition-colors">
        <div class="flex justify-between font-mono-tech text-[11px]">
          <span class="font-semibold ${isHigh ? "text-secondary" : "text-text-secondary"}">${escapeHtml(iss.key)}</span>
          <span class="${isHigh ? "text-secondary" : ""}">${escapeHtml(iss.priority)}</span>
        </div>
        <div class="text-[13px] font-medium text-text-primary">${escapeHtml(iss.title)}</div>
        <div class="flex justify-between text-[11px] font-mono-tech text-text-muted pt-1">
          <span>Est: ${Number(iss.points)} pts</span>
          ${isUnassigned
            ? `<button type="button" data-action="assign-me" data-issue-id="${escapeHtml(iss.id)}" class="text-text-primary font-medium hover:underline cursor-pointer">+ Assign</button>`
            : `<span>${escapeHtml(iss.assignee)}</span>`}
        </div>
      </div>
    `;
  }

  if (col === "in_dev") {
    const isAlert = !!iss.ai_alert;
    return `
      <div draggable="true" data-issue-id="${escapeHtml(iss.id)}" class="kanban-card bg-background border ${isAlert ? "border-secondary/40" : "border-border-subtle"} rounded-lg p-3 space-y-2 hover:border-outline transition-colors">
        <div class="flex justify-between font-mono-tech text-[11px]">
          <span class="font-semibold ${isAlert ? "text-secondary" : "text-accent"}">${escapeHtml(iss.key)}</span>
          <span>${escapeHtml(iss.assignee)}</span>
        </div>
        <div class="text-[13px] font-medium text-text-primary">${escapeHtml(iss.title)}</div>
        <div class="bg-surface border border-border-subtle rounded px-2 py-1 font-mono-tech text-[11px] flex justify-between items-center gap-2">
          ${iss.linked_sandbox
            ? `<a href="servers.html?q=${encodeURIComponent(iss.linked_sandbox)}" onclick="event.stopPropagation()" class="underline decoration-dotted hover:text-accent ${isAlert ? "text-secondary" : "text-text-primary"}" title="Open sandbox in Servers">${escapeHtml(iss.linked_sandbox)} ↗</a>`
            : `<span class="${isAlert ? "text-secondary" : ""}">${escapeHtml(iss.branch)}</span>`}
          <span class="${isAlert ? "text-secondary font-semibold" : "text-success"}">${escapeHtml(iss.badge_text || "ACTIVE")}</span>
        </div>
      </div>
    `;
  }

  if (col === "uat") {
    const isCanary = (iss.badge_text || "").includes("CANARY");
    return `
      <div draggable="true" data-issue-id="${escapeHtml(iss.id)}" class="kanban-card bg-background border border-border-subtle rounded-lg p-3 space-y-2 hover:border-outline transition-colors">
        <div class="flex justify-between font-mono-tech text-[11px]">
          <span class="font-semibold text-text-primary">${escapeHtml(iss.key)}</span>
          <span class="${isCanary ? "text-accent" : "text-success"}">${escapeHtml(iss.badge_text || "READY FOR QA")}</span>
        </div>
        <div class="text-[13px] font-medium text-text-primary">${escapeHtml(iss.title)}</div>
        <div class="flex justify-between text-[11px] font-mono-tech text-text-muted pt-1">
          <span>${escapeHtml(iss.branch || iss.linked_sandbox)}</span>
          <span>${escapeHtml(iss.meta_right || iss.assignee)}</span>
        </div>
      </div>
    `;
  }

  // done
  return `
    <div draggable="true" data-issue-id="${escapeHtml(iss.id)}" class="kanban-card bg-background border border-border-subtle rounded-lg p-3 space-y-2 hover:border-outline transition-colors">
      <div class="flex justify-between font-mono-tech text-[11px]">
        <span class="font-semibold text-success">${escapeHtml(iss.key)}</span>
        <span>${escapeHtml(iss.badge_text || "PROD")}</span>
      </div>
      <div class="text-[13px] font-medium text-text-primary">${escapeHtml(iss.title)}</div>
      <div class="flex justify-between text-[11px] font-mono-tech text-text-muted pt-1">
        <span>${Number(iss.points)} pts</span>
        <span>${escapeHtml(iss.meta_right || iss.assignee)}</span>
      </div>
    </div>
  `;
}

function renderKanban(issues) {
  const board = document.getElementById("kanbanBoard");
  board.innerHTML = COLUMNS.map((col) => {
    const colIssues = issues.filter((i) => i.status === col.key);
    return `
      <div class="kanban-col bg-surface border border-border rounded-xl p-3 space-y-3 min-h-[260px]" data-col-status="${col.key}">
        <div class="flex items-center justify-between px-1">
          <span class="font-mono-tech text-[11px] font-semibold uppercase text-text-primary">${col.title}</span>
          <span class="font-mono-tech text-[11px] text-text-muted">${colIssues.length}</span>
        </div>
        ${colIssues.map(renderCard).join("")}
      </div>
    `;
  }).join("");

  // Wire HTML5 Drag & Drop
  board.querySelectorAll(".kanban-card").forEach((card) => {
    card.addEventListener("dragstart", (e) => {
      card.classList.add("dragging");
      e.dataTransfer.setData("text/plain", card.dataset.issueId);
    });
    card.addEventListener("dragend", () => {
      card.classList.remove("dragging");
      board.querySelectorAll(".kanban-col").forEach((c) => c.classList.remove("drag-over"));
    });
  });

  board.querySelectorAll(".kanban-col").forEach((colEl) => {
    colEl.addEventListener("dragover", (e) => {
      e.preventDefault();
      colEl.classList.add("drag-over");
    });
    colEl.addEventListener("dragleave", () => {
      colEl.classList.remove("drag-over");
    });
    colEl.addEventListener("drop", async (e) => {
      e.preventDefault();
      colEl.classList.remove("drag-over");
      const issueId = e.dataTransfer.getData("text/plain");
      const targetStatus = colEl.dataset.colStatus;
      if (!issueId || !targetStatus) return;
      try {
        await api.patch(`/api/workflows/issues/${issueId}`, { status: targetStatus });
        showToast("Moved issue across Kanban stage", "success", 2000);
        await loadWorkflows();
      } catch (err) {
        showToast(err.message, "error");
      }
    });
  });
}

// ─── Event Listeners ───────────────────────────────────────────

document.getElementById("epicFilterBar").addEventListener("click", (e) => {
  const btn = e.target.closest("[data-epic]");
  if (!btn) return;
  state.epic = btn.dataset.epic;
  loadWorkflows();
});

document.getElementById("kanbanBoard").addEventListener("click", async (e) => {
  const assignBtn = e.target.closest("[data-action='assign-me']");
  if (assignBtn) {
    e.stopPropagation();
    const user = getUser();
    try {
      await api.patch(`/api/workflows/issues/${assignBtn.dataset.issueId}`, {
        assignee: user?.display_name || user?.username || "Alex Rivers",
      });
      showToast("Issue assigned to you", "success");
      await loadWorkflows();
    } catch (err) {
      showToast(err.message, "error");
    }
    return;
  }

  const card = e.target.closest(".kanban-card");
  if (!card) return;
  const iss = state.issues.find((i) => i.id === card.dataset.issueId);
  if (!iss) return;

  document.getElementById("editIssueId").value = iss.id;
  document.getElementById("issueModalKicker").textContent = iss.key;
  document.getElementById("issueModalTitle").textContent = `Edit ${iss.key}`;
  document.getElementById("issueTitle").value = iss.title;
  document.getElementById("issueEpic").value = iss.epic;
  document.getElementById("issueStatus").value = iss.status;
  document.getElementById("issuePriority").value = iss.priority;
  document.getElementById("issuePoints").value = iss.points;
  document.getElementById("issueAssignee").value = iss.assignee;
  document.getElementById("issueBranch").value = iss.branch || "";
  document.getElementById("issueSandbox").value = iss.linked_sandbox || "";
  document.getElementById("deleteIssueBtn").classList.remove("hidden");
  syncIssueSandboxLink();
  openModal("issueModal");
});

function syncIssueSandboxLink() {
  const sbLink = document.getElementById("issueOpenSandboxLink");
  const val = (document.getElementById("issueSandbox")?.value || "").trim();
  if (!sbLink) return;
  if (val) {
    sbLink.href = `servers.html?q=${encodeURIComponent(val)}`;
    sbLink.classList.remove("hidden");
  } else {
    sbLink.classList.add("hidden");
  }
}

document.getElementById("issueSandbox")?.addEventListener("input", syncIssueSandboxLink);

document.getElementById("openCreateIssueBtn").addEventListener("click", () => {
  document.getElementById("editIssueId").value = "";
  document.getElementById("issueModalKicker").textContent = "JIRA CLOUD SYNC";
  document.getElementById("issueModalTitle").textContent = "Create Sprint Issue";
  document.getElementById("issueForm").reset();
  document.getElementById("issueAssignee").value = "Unassigned";
  document.getElementById("deleteIssueBtn").classList.add("hidden");
  syncIssueSandboxLink();
  openModal("issueModal");
});

document.getElementById("issueForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const editId = document.getElementById("editIssueId").value;
  const payload = {
    title: document.getElementById("issueTitle").value.trim(),
    epic: document.getElementById("issueEpic").value,
    status: document.getElementById("issueStatus").value,
    priority: document.getElementById("issuePriority").value,
    points: Number(document.getElementById("issuePoints").value || 3),
    assignee: document.getElementById("issueAssignee").value.trim() || "Unassigned",
    branch: document.getElementById("issueBranch").value.trim(),
    linked_sandbox: document.getElementById("issueSandbox").value.trim(),
  };

  try {
    if (editId) {
      await api.patch(`/api/workflows/issues/${editId}`, payload);
      showToast("Sprint issue updated", "success");
    } else {
      const res = await api.post("/api/workflows/issues", payload);
      showToast(`Created ${res.key}`, "success");
    }
    closeModal("issueModal");
    await loadWorkflows();
  } catch (err) {
    showToast(err.message, "error");
  }
});

document.getElementById("deleteIssueBtn").addEventListener("click", async () => {
  const editId = document.getElementById("editIssueId").value;
  if (!editId) return;
  try {
    await api.delete(`/api/workflows/issues/${editId}`);
    closeModal("issueModal");
    showToast("Issue deleted", "info");
    await loadWorkflows();
  } catch (err) {
    showToast(err.message, "error");
  }
});

document.getElementById("syncJiraBtn").addEventListener("click", async () => {
  try {
    await api.post("/api/workflows/sync", {});
    showToast("Synchronized with Jira Cloud cleanly", "success");
    await loadWorkflows();
  } catch (err) {
    showToast(err.message, "error");
  }
});

document.getElementById("batchSandboxBtn").addEventListener("click", async () => {
  try {
    const res = await api.post("/api/workflows/batch-sandbox", {});
    showToast(res.message || "Sprint sandboxes verified", "success");
    await loadWorkflows();
  } catch (err) {
    showToast(err.message, "error");
  }
});

loadWorkflows();
