import { api, closeModal, escapeHtml, getUser, openModal, relativeTime, showToast } from "./api.js";
import { initShell } from "./shell.js";

await initShell({ activePage: "codecommit" });

const user = getUser();
const isAdminOrOwner = user && (user.role === "owner" || user.role === "admin");
if (isAdminOrOwner) {
  document.getElementById("ccAddRepoBtn").classList.remove("hidden");
  document.getElementById("ccAddApproverBtn").classList.remove("hidden");
}

let activeStatus = "all";
let repos = [];
let approvers = [];

document.querySelectorAll("[data-close-modal]").forEach((btn) => {
  btn.addEventListener("click", () => closeModal(btn.dataset.closeModal));
});
document.getElementById("mrRequiresDb").addEventListener("change", (e) => {
  document.getElementById("mrDbNotesWrap").classList.toggle("hidden", !e.target.checked);
});
document.getElementById("ccOpenMrModalBtn").addEventListener("click", () => openModal("ccMrModal"));
document.getElementById("ccAddApproverBtn").addEventListener("click", () => openModal("ccApproverModal"));
document.getElementById("ccAddRepoBtn").addEventListener("click", () => openModal("ccRepoModal"));

async function loadAll() {
  try {
    const [repoRes, mrRes] = await Promise.all([
      api.get("/api/codecommit/repos"),
      api.get(`/api/codecommit/mrs${activeStatus !== "all" ? `?status=${activeStatus}` : ""}`),
    ]);
    repos = repoRes.repos || [];
    approvers = mrRes.approvers || [];
    renderRepos();
    renderApprovers();
    renderMrs(mrRes.merge_requests || [], !!mrRes.can_approve);
  } catch (err) {
    showToast(err.message || "Failed to load CodeCommit data", "error");
  }
}

function renderRepos() {
  const el = document.getElementById("ccReposGrid");
  el.innerHTML = repos.map((r) => `
    <div class="bg-background border border-border rounded-lg p-3 flex flex-col sm:flex-row sm:items-center justify-between gap-2">
      <div>
        <div class="flex items-center gap-2">
          <span class="font-mono-tech text-[13px] font-semibold text-text-primary">${escapeHtml(r.repo_name)}</span>
          <span class="font-mono-tech text-[10px] px-1.5 py-0.5 rounded bg-surface border border-border text-text-secondary">${escapeHtml(r.environment || "UAT")}</span>
        </div>
        <div class="text-[12px] text-text-secondary mt-0.5">${escapeHtml(r.description || "")}</div>
      </div>
      <div class="font-mono-tech text-[11px] text-accent bg-accent/10 px-2 py-1 rounded shrink-0">
        ⚡ ${escapeHtml(r.codepipeline_name || "No pipeline linked")}
      </div>
    </div>
  `).join("");

  const sel = document.getElementById("mrRepo");
  sel.innerHTML = repos.map((r) => `<option value="${escapeHtml(r.repo_name)}">${escapeHtml(r.repo_name)}</option>`).join("");
}

function renderApprovers() {
  const el = document.getElementById("ccApproversList");
  el.innerHTML = approvers.map((a) => `
    <div class="bg-background border border-border rounded-lg px-3 py-2 flex items-center justify-between gap-2">
      <div>
        <div class="text-[13px] font-medium text-text-primary">${escapeHtml(a.display_name || a.username)} <span class="font-mono-tech text-[11px] text-text-muted">@${escapeHtml(a.username)}</span></div>
        <div class="font-mono-tech text-[10.5px] text-text-secondary">${escapeHtml(a.role_label || "Approver")}${a.email ? " · " + escapeHtml(a.email) : ""}</div>
      </div>
      ${isAdminOrOwner ? `<button type="button" data-rm-approver="${escapeHtml(a.username)}" class="text-[11px] font-mono-tech text-secondary hover:underline cursor-pointer">Remove</button>` : ""}
    </div>
  `).join("");

  el.querySelectorAll("[data-rm-approver]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        await api.delete(`/api/codecommit/approvers/${encodeURIComponent(btn.dataset.rmApprover)}`);
        showToast("Approver removed", "success");
        loadAll();
      } catch (err) { showToast(err.message, "error"); }
    });
  });
}

function renderMrs(mrs, canApprove) {
  const host = document.getElementById("ccMrsList");
  if (!mrs.length) {
    host.innerHTML = `<div class="text-center py-8 text-[13px] text-text-muted">No merge requests in this view yet.</div>`;
    return;
  }

  const badgeFor = (st) => {
    if (st === "merged") return `<span class="font-mono-tech text-[10.5px] font-semibold px-2 py-0.5 rounded bg-success/10 text-success">MERGED</span>`;
    if (st === "awaiting_db") return `<span class="font-mono-tech text-[10.5px] font-semibold px-2 py-0.5 rounded bg-amber-100 text-amber-800">AWAITING DB GATE</span>`;
    if (st === "rejected") return `<span class="font-mono-tech text-[10.5px] font-semibold px-2 py-0.5 rounded bg-secondary/10 text-secondary">REJECTED</span>`;
    return `<span class="font-mono-tech text-[10.5px] font-semibold px-2 py-0.5 rounded bg-accent/10 text-accent">READY TO APPROVE</span>`;
  };

  host.innerHTML = mrs.map((m) => {
    const dbBlocked = m.requires_db_change && m.db_change_status !== "completed";
    const showActions = m.status === "open" || m.status === "awaiting_db";
    return `
      <div class="bg-background border border-border rounded-xl p-4 space-y-2.5">
        <div class="flex flex-col sm:flex-row sm:items-start justify-between gap-2">
          <div>
            <div class="flex flex-wrap items-center gap-2">
              <span class="font-mono-tech text-[12px] font-bold text-text-primary">${escapeHtml(m.id)}</span>
              ${badgeFor(m.status)}
              ${m.ticket_id ? `<a href="workflows.html?q=${encodeURIComponent(m.ticket_id)}" class="font-mono-tech text-[10.5px] px-1.5 py-0.5 rounded bg-surface border border-border text-text-primary hover:underline">${escapeHtml(m.ticket_id)}</a>` : ""}
              ${m.requires_db_change ? `<span class="font-mono-tech text-[10.5px] px-1.5 py-0.5 rounded ${dbBlocked ? "bg-amber-100 text-amber-800" : "bg-success/10 text-success"}">DB: ${dbBlocked ? "PENDING" : "DONE ✓"}</span>` : ""}
            </div>
            <h3 class="font-display text-[15.5px] font-semibold text-text-primary mt-1">${escapeHtml(m.title)}</h3>
            <div class="font-mono-tech text-[11px] text-text-secondary mt-0.5">
              ${escapeHtml(m.repo_name)} · <span class="text-text-primary font-semibold">${escapeHtml(m.source_branch)}</span> → <span class="text-text-primary font-semibold">${escapeHtml(m.target_branch)}</span> · by ${escapeHtml(m.author_name || m.author)} · ${relativeTime(m.created_at)}
            </div>
          </div>

          <div class="flex flex-wrap items-center gap-2 shrink-0">
            ${showActions && dbBlocked ? `<button type="button" data-db-done="${escapeHtml(m.id)}" class="px-3 py-1.5 bg-amber-600 hover:bg-amber-700 text-white rounded-lg text-[12px] font-medium cursor-pointer">Mark DB Done</button>` : ""}
            ${showActions && canApprove ? `<button type="button" data-approve="${escapeHtml(m.id)}" ${dbBlocked ? "disabled title='Complete DB change first'" : ""} class="px-3 py-1.5 ${dbBlocked ? "bg-surface-container text-text-muted cursor-not-allowed" : "bg-success hover:opacity-90 text-white cursor-pointer"} rounded-lg text-[12px] font-semibold">Approve &amp; Run Pipeline</button>` : ""}
            ${showActions && canApprove ? `<button type="button" data-reject="${escapeHtml(m.id)}" class="px-3 py-1.5 bg-surface hover:bg-surface-container border border-border text-secondary rounded-lg text-[12px] font-medium cursor-pointer">Reject</button>` : ""}
          </div>
        </div>
        ${m.description ? `<p class="text-[12.5px] text-text-secondary">${escapeHtml(m.description)}</p>` : ""}
        <div class="flex flex-wrap items-center justify-between gap-2 pt-2 border-t border-border-subtle font-mono-tech text-[11px] text-text-muted">
          <span>Pipeline: <strong class="text-text-primary">${escapeHtml(m.codepipeline_name || "N/A")}</strong> · Status: <strong class="${m.pipeline_status === "SUCCEEDED" ? "text-success" : "text-accent"}">${escapeHtml(m.pipeline_status || "NOT_STARTED")}</strong>${m.pipeline_execution_id ? ` (${escapeHtml(m.pipeline_execution_id)})` : ""}</span>
          <span>Approvers: ${escapeHtml((m.approvers || []).join(", "))}</span>
        </div>
      </div>
    `;
  }).join("");

  host.querySelectorAll("[data-db-done]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        await api.post(`/api/codecommit/mrs/${btn.dataset.dbDone}/db-complete`, { comment: "DB changes verified and complete." });
        showToast("DB gate completed! Build approvers unlocked & emailed.", "success");
        loadAll();
      } catch (err) { showToast(err.message, "error"); }
    });
  });

  host.querySelectorAll("[data-approve]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        const res = await api.post(`/api/codecommit/mrs/${btn.dataset.approve}/approve`, { comment: "Approved via Xenon dashboard." });
        showToast(`Approved & merged! Pipeline started (${res.pipeline_execution_id || "triggered"}) & emails sent.`, "success");
        loadAll();
      } catch (err) { showToast(err.message, "error"); }
    });
  });

  host.querySelectorAll("[data-reject]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      try {
        await api.post(`/api/codecommit/mrs/${btn.dataset.reject}/reject`, { comment: "Please address review feedback." });
        showToast("Merge request rejected & team notified.", "info");
        loadAll();
      } catch (err) { showToast(err.message, "error"); }
    });
  });
}

document.querySelectorAll("#ccStatusTabs button").forEach((btn) => {
  btn.addEventListener("click", () => {
    activeStatus = btn.dataset.ccStatus;
    document.querySelectorAll("#ccStatusTabs button").forEach((b) => {
      b.className = b === btn
        ? "px-3 py-1 rounded-full bg-primary text-on-primary text-[12px] font-medium cursor-pointer"
        : "px-3 py-1 rounded-full bg-background border border-border text-[12px] font-medium cursor-pointer";
    });
    loadAll();
  });
});

document.getElementById("ccMrForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    await api.post("/api/codecommit/mrs", {
      repo_name: document.getElementById("mrRepo").value,
      source_branch: document.getElementById("mrSource").value.trim(),
      target_branch: document.getElementById("mrTarget").value.trim(),
      title: document.getElementById("mrTitle").value.trim(),
      description: document.getElementById("mrDesc").value.trim(),
      ticket_id: document.getElementById("mrTicket").value.trim(),
      requires_db_change: document.getElementById("mrRequiresDb").checked,
      db_change_notes: document.getElementById("mrDbNotes").value.trim(),
    });
    closeModal("ccMrModal");
    e.target.reset();
    document.getElementById("mrDbNotesWrap").classList.add("hidden");
    showToast("Merge Request raised & configured emails notified!", "success");
    loadAll();
  } catch (err) { showToast(err.message, "error"); }
});

document.getElementById("ccApproverForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    await api.post("/api/codecommit/approvers", {
      username: document.getElementById("apUsername").value.trim(),
      display_name: document.getElementById("apDisplay").value.trim(),
      email: document.getElementById("apEmail").value.trim(),
      role_label: document.getElementById("apRole").value.trim(),
    });
    closeModal("ccApproverModal");
    e.target.reset();
    showToast("Approver added!", "success");
    loadAll();
  } catch (err) { showToast(err.message, "error"); }
});

document.getElementById("ccRepoForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    await api.post("/api/codecommit/repos", {
      repo_name: document.getElementById("rpName").value.trim(),
      codepipeline_name: document.getElementById("rpPipeline").value.trim(),
      branches: document.getElementById("rpBranches").value.split(",").map((s) => s.trim()).filter(Boolean),
      environment: document.getElementById("rpEnv").value.trim() || "UAT",
      description: document.getElementById("rpDesc").value.trim(),
    });
    closeModal("ccRepoModal");
    e.target.reset();
    showToast("Repository registered!", "success");
    loadAll();
  } catch (err) { showToast(err.message, "error"); }
});

loadAll();
