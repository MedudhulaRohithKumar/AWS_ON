import {
  api,
  closeModal,
  escapeHtml,
  formatDate,
  hasPermission,
  isAdmin,
  openModal,
  showConfirm,
  showToast,
} from "./api.js";
import { initShell } from "./shell.js";

const urlParams = new URLSearchParams(window.location.search);
const state = {
  status: "all",
  environment: "all",
  q: urlParams.get("q") || "",
  jnStatus: null,
  selectedPipelineKey: "",
  historyMode: "selected", // selected | all
  pollTimer: null,
};

await initShell({
  activePage: "pipelines",
  onSearch: (q) => {
    state.q = q;
    loadPipelines();
  },
});

document.getElementById("openManageInfraBtn").classList.toggle("hidden", !hasPermission("servers.manage_infra"));
document.getElementById("openManageJobsBtn").classList.toggle("hidden", !hasPermission("pipelines.manage"));
document.getElementById("openWebhookSesBtn")?.classList.toggle("hidden", !hasPermission("pipelines.manage"));
document.getElementById("openCanarySettingsBtn").classList.toggle("hidden", !hasPermission("pipelines.manage"));
document.getElementById("openTriggerRunBtn").classList.toggle("hidden", !hasPermission("pipelines.deploy"));
if (!hasPermission("pipelines.deploy")) {
  document.getElementById("jnDeploySubmitBtn")?.classList.add("hidden");
}

document.querySelectorAll("[data-close-modal]").forEach((btn) => {
  btn.addEventListener("click", () => closeModal(btn.dataset.closeModal));
});
document.querySelectorAll(".op-modal-overlay").forEach((ov) => {
  ov.addEventListener("click", (e) => { if (e.target === ov) ov.classList.remove("active"); });
});
document.getElementById("closePipeDrawerBtn").addEventListener("click", () => {
  document.getElementById("pipelineDrawer").classList.remove("active");
});
document.getElementById("pipelineDrawer").addEventListener("click", (e) => {
  if (e.target.id === "pipelineDrawer") e.currentTarget.classList.remove("active");
});

// ════════════════════════════════════════════════════════════════
// JENKINS ENGINE UI LOGIC (Infra, Lock, SVN Deploy, Live Stages, History)
// ════════════════════════════════════════════════════════════════

async function loadJenkinsStatus() {
  try {
    const data = await api.getPoll("/api/pipelines/jenkins/status");
    state.jnStatus = data;
    renderJenkinsSection(data);
    await loadJenkinsHistory();
  } catch (err) {
    showToast(err.message || "Failed to load Jenkins orchestrator", "error");
  }
}

function renderJenkinsSection(data) {
  const infraMap = data.infra || {};
  const jobs = data.jobs || [];
  const lock = data.lock;

  // Lock Banner
  const lockBanner = document.getElementById("jnLockBanner");
  const releaseBtn = document.getElementById("jnForceReleaseLockBtn");
  if (lock && lock.active) {
    lockBanner.classList.remove("hidden");
    document.getElementById("jnLockMsg").textContent = lock.external
      ? `Jenkins busy: ${lock.label} is running externally on Jenkins.`
      : `Deployment lock held on ${lock.label || lock.pipeline_key} by ${lock.triggered_by} (${lock.svn_url || ""}).`;
    releaseBtn.classList.toggle("hidden", !hasPermission("pipelines.manage") || !!lock.external);
  } else {
    lockBanner.classList.add("hidden");
  }

  // Pipeline Selector
  const select = document.getElementById("jnPipelineSelect");
  if (jobs.length) {
    if (!state.selectedPipelineKey || !jobs.some((j) => j.pipeline_key === state.selectedPipelineKey)) {
      state.selectedPipelineKey = jobs[0].pipeline_key;
    }
    select.innerHTML = jobs.map((j) => `
      <option value="${escapeHtml(j.pipeline_key)}" ${j.pipeline_key === state.selectedPipelineKey ? "selected" : ""}>
        ${escapeHtml(j.label)} [${escapeHtml(j.technology)}]
      </option>
    `).join("");

    const svnInput = document.getElementById("jnSvnUrlInput");
    const selectedJob = jobs.find((j) => j.pipeline_key === state.selectedPipelineKey);
    if (selectedJob && !svnInput.dataset.userEdited) {
      svnInput.value = selectedJob.default_svn_url || "";
    }
  } else {
    select.innerHTML = `<option value="">No Jenkins pipelines assigned to your user</option>`;
  }

  // Infra Cards
  const selectedJob = jobs.find((j) => j.pipeline_key === state.selectedPipelineKey);
  const reqSet = new Set(selectedJob?.required_infra || []);
  const entries = Object.values(infraMap);
  const readyCount = entries.filter((x) => x.ready).length;
  document.getElementById("jnInfraSummary").textContent = `${readyCount}/${entries.length} nodes ready`;

  const canControlInfra = hasPermission("servers.control");
  document.getElementById("jnInfraGrid").innerHTML = entries.map((inf) => {
    const isReq = reqSet.has(inf.key);
    return `
      <div class="p-3 rounded-lg bg-background border ${isReq ? "border-primary/40" : "border-border-subtle"} flex items-center justify-between gap-2">
        <div class="min-w-0">
          <div class="flex items-center gap-1.5">
            <span class="w-2 h-2 rounded-full ${inf.ready ? "bg-success" : "bg-secondary"} shrink-0"></span>
            <span class="text-[12.5px] font-semibold text-text-primary truncate">${escapeHtml(inf.display_name)}</span>
          </div>
          <div class="font-mono-tech text-[10.5px] text-text-muted truncate mt-0.5">${escapeHtml(inf.type.toUpperCase())} · ${escapeHtml(inf.raw)} · ${escapeHtml(inf.technology)}</div>
        </div>
        ${inf.ready
          ? `<span class="font-mono-tech text-[10px] font-semibold text-success shrink-0">READY</span>`
          : (canControlInfra
              ? `<button type="button" data-start-infra="${escapeHtml(inf.key)}" class="px-2 py-1 rounded bg-primary text-on-primary text-[11px] font-medium cursor-pointer shrink-0">Start</button>`
              : `<span class="font-mono-tech text-[10px] text-secondary shrink-0">STOPPED</span>`
            )
        }
      </div>
    `;
  }).join("");

  // Gate deploy button if required infra stopped, lock held, or missing pipelines.deploy
  const missingReq = Array.from(reqSet).some((k) => infraMap[k] && !infraMap[k].ready);
  const deployBtn = document.getElementById("jnDeploySubmitBtn");
  deployBtn.disabled = !hasPermission("pipelines.deploy") || !state.selectedPipelineKey || missingReq || !!(lock && lock.active);

  // Render active or last build stages
  const build = data.active_build || data.last_build;
  renderStagesPanel(build, !!data.active_build);

  if (data.active_build && !state.pollTimer) {
    startStagePolling();
  } else if (!data.active_build && state.pollTimer) {
    clearInterval(state.pollTimer);
    state.pollTimer = null;
  }
}

function renderStagesPanel(build, isActive) {
  const panel = document.getElementById("jnStagePanel");
  if (!build) {
    panel.classList.add("hidden");
    return;
  }
  panel.classList.remove("hidden");
  document.getElementById("jnBuildMetaTitle").textContent = `${build.label || build.jenkins_job} ${build.build_number ? "#" + build.build_number : ""}`;
  document.getElementById("jnBuildMetaSub").textContent = `By ${build.triggered_by || "—"} · SVN: ${build.svn_url || "—"}`;

  const st = String(build.status || "IN_PROGRESS").toUpperCase();
  const badge = document.getElementById("jnBuildStatusBadge");
  badge.textContent = st;
  badge.className = "font-mono-tech text-[10.5px] font-semibold uppercase px-2.5 py-1 rounded " + (
    st === "SUCCESS" ? "bg-success/10 text-success"
      : st === "FAILED" || st === "ABORTED" ? "bg-secondary/10 text-secondary"
      : "bg-accent/10 text-accent"
  );

  const stages = build.stages || [];
  document.getElementById("jnStagesRow").innerHTML = stages.map((s) => {
    const sst = String(s.status || "").toUpperCase();
    const borderCls = sst === "FAILED" ? "border-secondary" : sst === "SUCCESS" ? "border-success/40" : "border-border";
    const statusCls = sst === "FAILED" ? "text-secondary" : sst === "SUCCESS" ? "text-success" : "text-accent";
    const hasLog = !!(s.log && s.log.trim());
    return `
      <div class="p-3 bg-background border ${borderCls} rounded-lg flex flex-col justify-between gap-2">
        <div>
          <div class="flex items-center justify-between font-mono-tech text-[10.5px] ${statusCls} font-semibold">
            <span>${escapeHtml(sst)}</span>
            <span>${escapeHtml(s.duration || (isActive ? "…" : ""))}</span>
          </div>
          <div class="text-[13px] font-semibold text-text-primary mt-0.5">${escapeHtml(s.name)}</div>
        </div>
        ${hasLog
          ? `<button type="button" data-stage-log-idx="${escapeHtml(s.id || s.name)}" class="text-left font-mono-tech text-[11px] text-accent hover:underline cursor-pointer">Inspect Stage Log →</button>`
          : `<span class="font-mono-tech text-[10.5px] text-text-muted">${sst === "NOT_EXECUTED" ? "Skipped" : "No visible log"}</span>`
        }
      </div>
    `;
  }).join("");

  panel._currentBuild = build;
}

function startStagePolling() {
  if (state.pollTimer) return;
  state.pollTimer = setInterval(async () => {
    try {
      const res = await api.getPoll("/api/pipelines/jenkins/stages");
      if (res?.build) {
        renderStagesPanel(res.build, !!res.active);
      }
      if (!res?.active) {
        clearInterval(state.pollTimer);
        state.pollTimer = null;
        await loadJenkinsStatus();
      }
    } catch { /* ignore transient poll failure */ }
  }, 900);
}

async function loadJenkinsHistory() {
  try {
    const endpoint = (state.historyMode === "selected" && state.selectedPipelineKey)
      ? `/api/pipelines/jenkins/history/${encodeURIComponent(state.selectedPipelineKey)}`
      : "/api/pipelines/jenkins/build-history";
    const data = await api.get(endpoint);
    const builds = data?.builds || [];
    const container = document.getElementById("jnHistoryList");
    if (!builds.length) {
      container.innerHTML = `<div class="p-4 bg-background border border-border rounded-lg text-[12.5px] text-text-muted">No recorded Jenkins builds in the 7-day IST window.</div>`;
      return;
    }
    container.innerHTML = builds.slice(0, 8).map((b) => {
      const ok = String(b.status).toUpperCase() === "SUCCESS";
      return `
        <div class="p-3 bg-background border border-border-subtle rounded-lg flex flex-wrap items-center justify-between gap-2 text-[12.5px]">
          <div class="flex flex-wrap items-center gap-2.5">
            <span class="font-mono-tech text-[10px] font-semibold uppercase px-2 py-0.5 rounded ${ok ? "bg-success/10 text-success" : "bg-secondary/10 text-secondary"}">${escapeHtml(b.status)}</span>
            <span class="font-semibold text-text-primary">${escapeHtml(b.label || b.jenkins_job)} #${b.build_number}</span>
            <span class="font-mono-tech text-[11px] text-text-muted">by ${escapeHtml(b.triggered_by)} · ${escapeHtml(formatDate(b.timestamp))}</span>
          </div>
          <button type="button" data-hist-logs="${escapeHtml(b.entry_id)}" class="px-2.5 py-1 bg-surface border border-border hover:border-primary rounded text-[11.5px] font-medium cursor-pointer">View Logs →</button>
        </div>
      `;
    }).join("");
  } catch { /* ignore */ }
}

document.getElementById("jnPipelineSelect").addEventListener("change", (e) => {
  state.selectedPipelineKey = e.target.value;
  delete document.getElementById("jnSvnUrlInput").dataset.userEdited;
  if (state.jnStatus) renderJenkinsSection(state.jnStatus);
  loadJenkinsHistory();
});

document.getElementById("jnSvnUrlInput").addEventListener("input", (e) => {
  e.target.dataset.userEdited = "1";
});

document.getElementById("jnDeployForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const pipeline_key = document.getElementById("jnPipelineSelect").value;
  const svn_url = document.getElementById("jnSvnUrlInput").value.trim();
  if (!pipeline_key || !svn_url) return;

  try {
    const res = await api.post("/api/pipelines/jenkins/deploy", { pipeline_key, svn_url });
    showToast(res.message || "Jenkins deployment started", "success");
    await loadJenkinsStatus();
    startStagePolling();
  } catch (err) {
    showToast(err.message || "Deploy rejected", "error");
  }
});

document.getElementById("jnInfraGrid").addEventListener("click", async (e) => {
  const btn = e.target.closest("[data-start-infra]");
  if (!btn) return;
  try {
    await api.post(`/api/servers/infra/${encodeURIComponent(btn.dataset.startInfra)}/start`, {});
    showToast(`Started ${btn.dataset.startInfra}`, "success");
    await loadJenkinsStatus();
  } catch (err) {
    showToast(err.message, "error");
  }
});

document.getElementById("jnForceReleaseLockBtn").addEventListener("click", async () => {
  try {
    await api.post("/api/pipelines/jenkins/release-lock", {});
    showToast("Deployment lock force-released", "warning");
    await loadJenkinsStatus();
  } catch (err) { showToast(err.message, "error"); }
});

document.getElementById("jnStagesRow").addEventListener("click", (e) => {
  const btn = e.target.closest("[data-stage-log-idx]");
  if (!btn) return;
  const b = document.getElementById("jnStagePanel")._currentBuild;
  const sid = btn.dataset.stageLogIdx;
  const stage = (b?.stages || []).find((s) => String(s.id || s.name) === sid);
  if (!stage) return;
  document.getElementById("pipeDrawerKicker").textContent = `${b.label || b.jenkins_job} · STAGE`;
  document.getElementById("pipeDrawerTitle").textContent = stage.name;
  document.getElementById("pipeDrawerBody").innerHTML = `
    <pre class="bg-primary text-white/90 rounded-xl p-4 font-mono-tech text-[12px] whitespace-pre-wrap leading-relaxed">${escapeHtml(stage.log || "(No logs recorded for this stage)")}</pre>
  `;
  document.getElementById("pipelineDrawer").classList.add("active");
});

document.getElementById("jnHistoryList").addEventListener("click", async (e) => {
  const btn = e.target.closest("[data-hist-logs]");
  if (!btn) return;
  try {
    const res = await api.get(`/api/pipelines/jenkins/build-logs/${encodeURIComponent(btn.dataset.histLogs)}`);
    document.getElementById("pipeDrawerKicker").textContent = `BUILD #${res.build_number} (${res.status})`;
    document.getElementById("pipeDrawerTitle").textContent = `${res.label || res.jenkins_job}`;
    document.getElementById("pipeDrawerBody").innerHTML = (res.stages || []).map((st) => `
      <div class="space-y-1">
        <div class="flex items-center justify-between font-mono-tech text-[11px] font-semibold">
          <span>${escapeHtml(st.name)}</span>
          <span class="${st.status === "FAILED" ? "text-secondary" : "text-success"}">${escapeHtml(st.status)}</span>
        </div>
        <pre class="bg-primary text-white/90 rounded-lg p-3 font-mono-tech text-[11.5px] whitespace-pre-wrap">${escapeHtml(st.log || "(Redacted or empty)")}</pre>
      </div>
    `).join("");
    document.getElementById("pipelineDrawer").classList.add("active");
  } catch (err) {
    showToast(err.message, "error");
  }
});

document.getElementById("jnHistSelectedBtn").addEventListener("click", () => {
  state.historyMode = "selected";
  document.getElementById("jnHistSelectedBtn").className = "px-2.5 py-1 rounded bg-primary text-on-primary cursor-pointer";
  document.getElementById("jnHistAllBtn").className = "px-2.5 py-1 rounded bg-background border border-border text-text-secondary cursor-pointer";
  loadJenkinsHistory();
});
document.getElementById("jnHistAllBtn").addEventListener("click", () => {
  state.historyMode = "all";
  document.getElementById("jnHistAllBtn").className = "px-2.5 py-1 rounded bg-primary text-on-primary cursor-pointer";
  document.getElementById("jnHistSelectedBtn").className = "px-2.5 py-1 rounded bg-background border border-border text-text-secondary cursor-pointer";
  loadJenkinsHistory();
});

// ─── Manage Infra Modal (Admin/Owner) ───────────────────────────
let infraModalCache = [];
let editingInfraKey = null;

function resetInfraForm() {
  editingInfraKey = null;
  const form = document.getElementById("infraUpsertForm");
  form?.reset();
  const keyEl = document.getElementById("infKey");
  const typeEl = document.getElementById("infType");
  if (keyEl) keyEl.disabled = false;
  if (typeEl) typeEl.disabled = false;
  const banner = document.getElementById("infEditBanner");
  if (banner) {
    banner.classList.add("hidden");
    banner.classList.remove("flex");
  }
  const btn = document.getElementById("infSubmitBtn");
  if (btn) btn.textContent = "Save Infra Entry";
}

async function refreshInfraModal() {
  const res = await api.get("/api/servers/infra");
  const list = res?.infra || [];
  infraModalCache = list;
  document.getElementById("infraModalList").innerHTML = list.map((inf) => `
    <div class="p-3 bg-background border border-border rounded-lg flex items-center justify-between gap-2 text-[12px]">
      <div>
        <div class="font-semibold text-text-primary">${escapeHtml(inf.display_name)} <code class="font-mono-tech text-[11px] text-text-muted">[${escapeHtml(inf.key)}]</code></div>
        <div class="font-mono-tech text-[11px] text-text-secondary">${escapeHtml(inf.type)} · ${escapeHtml(inf.technology)} · ${escapeHtml(inf.value || "unconfigured")}</div>
      </div>
      <div class="flex items-center gap-1.5">
        <button type="button" data-edit-infra="${escapeHtml(inf.key)}" class="px-2 py-1 border border-border rounded text-text-primary hover:bg-surface-container cursor-pointer">Edit</button>
        ${inf.builtin
          ? `<span class="font-mono-tech text-[10px] px-2 py-0.5 rounded bg-surface border border-border text-text-muted">BUILTIN</span>`
          : `<button type="button" data-del-infra="${escapeHtml(inf.key)}" class="px-2 py-1 border border-border rounded text-secondary hover:bg-secondary/10 cursor-pointer">Delete</button>`
        }
      </div>
    </div>
  `).join("");
}

document.getElementById("openManageInfraBtn").addEventListener("click", async () => {
  resetInfraForm();
  await refreshInfraModal();
  openModal("manageInfraModal");
});

document.getElementById("infCancelEditBtn")?.addEventListener("click", resetInfraForm);

document.getElementById("infraModalList").addEventListener("click", async (e) => {
  const edit = e.target.closest("[data-edit-infra]");
  if (edit) {
    const inf = infraModalCache.find((x) => x.key === edit.dataset.editInfra);
    if (!inf) return;
    editingInfraKey = inf.key;
    document.getElementById("infKey").value = inf.key;
    document.getElementById("infKey").disabled = true;
    document.getElementById("infName").value = inf.display_name || "";
    document.getElementById("infValue").value = inf.value || "";
    document.getElementById("infType").value = inf.type === "db" ? "db" : "instance";
    document.getElementById("infType").disabled = !!inf.builtin;
    document.getElementById("infTech").value = inf.technology || "both";
    document.getElementById("infEditLabel").textContent = inf.key;
    const banner = document.getElementById("infEditBanner");
    banner.classList.remove("hidden");
    banner.classList.add("flex");
    document.getElementById("infSubmitBtn").textContent = "Update Infra Entry";
    return;
  }

  const del = e.target.closest("[data-del-infra]");
  if (!del) return;
  try {
    await api.delete(`/api/servers/infra/${encodeURIComponent(del.dataset.delInfra)}`);
    if (editingInfraKey === del.dataset.delInfra) resetInfraForm();
    showToast("Infra removed", "info");
    await refreshInfraModal();
    await loadJenkinsStatus();
  } catch (err) { showToast(err.message, "error"); }
});

document.getElementById("infraUpsertForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const payload = {
    key: editingInfraKey || document.getElementById("infKey").value.trim(),
    display_name: document.getElementById("infName").value.trim(),
    value: document.getElementById("infValue").value.trim(),
    type: document.getElementById("infType").value,
    technology: document.getElementById("infTech").value,
  };
  try {
    if (editingInfraKey) {
      await api.put(`/api/servers/infra/${encodeURIComponent(editingInfraKey)}`, payload);
      showToast(`Updated infra entry '${editingInfraKey}'`, "success");
    } else {
      await api.post("/api/servers/infra", payload);
      showToast("Saved infrastructure entry", "success");
    }
    resetInfraForm();
    await refreshInfraModal();
    await loadJenkinsStatus();
  } catch (err) { showToast(err.message, "error"); }
});

// ─── Manage Jenkins Jobs Modal ──────────────────────────────────
let jobsModalCache = [];
let editingJobKey = null;

function resetJobForm() {
  editingJobKey = null;
  document.getElementById("jobUpsertForm")?.reset();
  const keyEl = document.getElementById("jobKey");
  if (keyEl) keyEl.disabled = false;
  document.getElementById("jobReqInfra").value = "jenkins, uat, db";
  const banner = document.getElementById("jobEditBanner");
  if (banner) {
    banner.classList.add("hidden");
    banner.classList.remove("flex");
  }
  const btn = document.getElementById("jobSubmitBtn");
  if (btn) btn.textContent = "Save Pipeline";
}

async function refreshJobsModal() {
  const res = await api.get("/api/pipelines/jenkins/jobs");
  const list = res?.jobs || [];
  jobsModalCache = list;
  document.getElementById("jobsModalList").innerHTML = list.map((j) => `
    <div class="p-3 bg-background border border-border rounded-lg flex items-center justify-between gap-2 text-[12px]">
      <div>
        <div class="font-semibold text-text-primary">${escapeHtml(j.label)} <code class="font-mono-tech text-[11px] text-text-muted">[${escapeHtml(j.pipeline_key)}]</code></div>
        <div class="font-mono-tech text-[11px] text-text-secondary">Job: ${escapeHtml(j.jenkins_job)} · Infra: ${escapeHtml((j.required_infra || []).join(", "))}</div>
      </div>
      <div class="flex items-center gap-1.5">
        <button type="button" data-edit-job="${escapeHtml(j.pipeline_key)}" class="px-2 py-1 border border-border rounded text-text-primary hover:bg-surface-container cursor-pointer">Edit</button>
        <button type="button" data-del-job="${escapeHtml(j.pipeline_key)}" class="px-2 py-1 border border-border rounded text-secondary hover:bg-secondary/10 cursor-pointer">Delete</button>
      </div>
    </div>
  `).join("");
}

document.getElementById("openManageJobsBtn").addEventListener("click", async () => {
  resetJobForm();
  await refreshJobsModal();
  openModal("manageJobsModal");
});

document.getElementById("jobCancelEditBtn")?.addEventListener("click", resetJobForm);

document.getElementById("jobsModalList").addEventListener("click", async (e) => {
  const edit = e.target.closest("[data-edit-job]");
  if (edit) {
    const j = jobsModalCache.find((x) => x.pipeline_key === edit.dataset.editJob);
    if (!j) return;
    editingJobKey = j.pipeline_key;
    document.getElementById("jobKey").value = j.pipeline_key;
    document.getElementById("jobKey").disabled = true;
    document.getElementById("jobJenkinsName").value = j.jenkins_job || "";
    document.getElementById("jobLabel").value = j.label || "";
    document.getElementById("jobTech").value = j.technology || "Java";
    document.getElementById("jobReqInfra").value = (j.required_infra || []).join(", ");
    document.getElementById("jobDefaultSvn").value = j.default_svn_url || "";
    document.getElementById("jobEditLabel").textContent = j.pipeline_key;
    const banner = document.getElementById("jobEditBanner");
    banner.classList.remove("hidden");
    banner.classList.add("flex");
    document.getElementById("jobSubmitBtn").textContent = "Update Pipeline";
    return;
  }

  const del = e.target.closest("[data-del-job]");
  if (!del) return;
  try {
    await api.delete(`/api/pipelines/jenkins/jobs/${encodeURIComponent(del.dataset.delJob)}`);
    if (editingJobKey === del.dataset.delJob) resetJobForm();
    showToast("Pipeline deleted", "info");
    await refreshJobsModal();
    await loadJenkinsStatus();
  } catch (err) { showToast(err.message, "error"); }
});

document.getElementById("jobUpsertForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const payload = {
    pipeline_key: editingJobKey || document.getElementById("jobKey").value.trim(),
    jenkins_job: document.getElementById("jobJenkinsName").value.trim(),
    label: document.getElementById("jobLabel").value.trim(),
    technology: document.getElementById("jobTech").value,
    required_infra: document.getElementById("jobReqInfra").value.split(",").map((s) => s.trim()).filter(Boolean),
    default_svn_url: document.getElementById("jobDefaultSvn").value.trim(),
  };
  try {
    if (editingJobKey) {
      await api.put(`/api/pipelines/jenkins/jobs/${encodeURIComponent(editingJobKey)}`, payload);
      showToast(`Updated pipeline '${editingJobKey}'`, "success");
    } else {
      await api.post("/api/pipelines/jenkins/jobs", payload);
      showToast("Jenkins pipeline saved", "success");
    }
    resetJobForm();
    await refreshJobsModal();
    await loadJenkinsStatus();
  } catch (err) { showToast(err.message, "error"); }
});

// ════════════════════════════════════════════════════════════════
// CANARY FLEET TRACKS
// ════════════════════════════════════════════════════════════════

async function loadPipelines() {
  const params = new URLSearchParams();
  if (state.status !== "all") params.set("status", state.status);
  if (state.environment !== "all") params.set("environment", state.environment);
  if (state.q.trim()) params.set("q", state.q.trim());

  try {
    const data = await api.get(`/api/pipelines?${params.toString()}`);
    renderKpis(data.summary || {});
    renderFilterChips(data.counts || {});
    renderRuns(data.runs || []);
  } catch (err) {
    showToast(err.message || "Failed to load pipelines", "error");
  }
}

function renderKpis(s) {
  document.getElementById("kpiPipelinesTotal").textContent = String(s.active_pipelines ?? 12);
  document.getElementById("kpiPipelinesFlight").textContent = `${s.in_flight ?? 3} live deployments in flight`;
  document.getElementById("kpiSuccessRate").textContent = `${s.success_rate_pct ?? 98.4}%`;
  document.getElementById("kpiSuccessMeta").textContent = `${s.passed_count ?? 388} passed · ${s.rejected_count ?? 6} rejected`;
  document.getElementById("kpiBuildTime").textContent = s.avg_build_time || "3m 48s";
  document.getElementById("kpiBlockedCount").textContent = String(s.incidents_blocked ?? 4);
}

function renderFilterChips(counts) {
  const labels = {
    all: `All (${counts.all ?? 0})`,
    running: `Running (${counts.running ?? 0})`,
    canary: `Canary (${counts.canary ?? 0})`,
    failed: `Failed (${counts.failed ?? 0})`,
    passed: `Passed (${counts.passed ?? 0})`,
  };
  document.querySelectorAll("[data-status-filter]").forEach((btn) => {
    const f = btn.dataset.statusFilter;
    btn.textContent = labels[f] || f;
    const active = state.status === f;
    if (active) {
      btn.className = "px-3 py-1 rounded-full bg-primary text-on-primary font-medium cursor-pointer";
    } else if (f === "failed") {
      btn.className = "px-3 py-1 rounded-full bg-background border border-border text-secondary hover:bg-secondary/5 cursor-pointer";
    } else {
      btn.className = "px-3 py-1 rounded-full bg-background border border-border text-text-secondary hover:text-text-primary cursor-pointer";
    }
  });
}

function renderRuns(runs) {
  const container = document.getElementById("pipelinesList");
  if (!runs.length) {
    container.innerHTML = `<div class="bg-surface border border-border rounded-xl p-10 text-center text-[13.5px] text-text-secondary">No pipeline runs match the selected filters.</div>`;
    return;
  }

  container.innerHTML = runs.map((run) => {
    if (run.status === "canary") {
      const stages = (run.stages || []).map((st) => {
        const isCanary = st.status === "canary";
        const isPassed = st.status === "passed";
        return `
          <div class="bg-background border ${isCanary ? "border-primary" : "border-border-subtle"} rounded-lg p-3">
            <div class="flex justify-between font-mono-tech text-[10.5px] ${isCanary ? "text-text-primary font-semibold" : "text-text-muted"} mb-1">
              <span>${escapeHtml(st.name)}</span>
              <span class="${isPassed ? "text-success" : ""}">${isPassed ? "✓" : escapeHtml(st.duration)}</span>
            </div>
            <div class="text-[13px] font-semibold text-text-primary">${isCanary ? "LIVE MONITORING" : `${escapeHtml(st.status.toUpperCase())} (${escapeHtml(st.duration)})`}</div>
            <div class="font-mono-tech text-[11px] text-text-secondary mt-0.5">${escapeHtml(st.detail)}</div>
          </div>
        `;
      }).join("");

      return `
        <section class="bg-surface border border-border rounded-xl p-5 space-y-4">
          <div class="flex flex-col xl:flex-row xl:items-center justify-between gap-4 pb-4 border-b border-border-subtle">
            <div>
              <div class="flex flex-wrap items-center gap-2">
                <h2 class="font-display font-semibold text-[17px] text-text-primary">${escapeHtml(run.name)}</h2>
                <span class="font-mono-tech text-[10px] font-semibold uppercase px-2 py-0.5 rounded bg-primary text-on-primary">CANARY ${Number(run.canary_pct)}% TRAFFIC</span>
                <span class="font-mono-tech text-[11px] text-text-muted">Run #${run.run_number}</span>
              </div>
              <div class="flex flex-wrap items-center gap-2.5 mt-1.5 text-[12.5px] text-text-secondary">
                <span>Target: ${escapeHtml(run.target_env)}</span>
                <span>·</span>
                <span>Triggered by <strong class="text-text-primary">${escapeHtml(run.triggered_by)}</strong></span>
                <span>·</span>
                <code class="font-mono-tech text-[11.5px] bg-background border border-border-subtle px-1.5 py-0.5 rounded text-text-primary">${escapeHtml(run.commit_sha)}: ${escapeHtml(run.commit_message)}</code>
              </div>
            </div>
            <div class="flex items-center gap-2 bg-background border border-border rounded-lg px-3 py-1.5">
              <span class="text-[12px] font-medium text-success">${escapeHtml(run.sentinel_status)}</span>
              <button type="button" data-action="rollback" data-run-id="${escapeHtml(run.id)}" class="px-2.5 py-1 bg-surface border border-border hover:bg-surface-container rounded text-[12px] font-medium text-secondary cursor-pointer">1-Click Revert</button>
            </div>
          </div>

          <div class="grid grid-cols-1 md:grid-cols-4 gap-3">${stages}</div>

          <div class="flex flex-wrap items-center justify-between gap-3 pt-2">
            <div class="flex items-center gap-2">
              <button type="button" data-action="promote" data-run-id="${escapeHtml(run.id)}" class="px-4 py-1.5 bg-primary hover:bg-primary-hover text-on-primary rounded-lg text-[13px] font-medium cursor-pointer">Promote 100% to Prod</button>
              <button type="button" data-action="rollback" data-run-id="${escapeHtml(run.id)}" class="px-3.5 py-1.5 bg-surface hover:bg-surface-container border border-border rounded-lg text-[13px] font-medium text-secondary cursor-pointer">Instant Canary Rollback</button>
            </div>
            <div class="flex items-center gap-2">
              <button type="button" data-action="artifacts" data-run-id="${escapeHtml(run.id)}" class="px-3 py-1.5 bg-background border border-border rounded-lg text-[12.5px] font-medium text-text-primary cursor-pointer">Artifacts (${(run.artifacts || []).length})</button>
              <button type="button" data-action="logs" data-run-id="${escapeHtml(run.id)}" class="px-3 py-1.5 bg-background border border-border rounded-lg text-[12.5px] font-medium text-text-primary cursor-pointer">Stream Logs</button>
            </div>
          </div>
        </section>
      `;
    }

    if (run.status === "running") {
      return `
        <section class="bg-surface border border-border rounded-xl p-5 space-y-3">
          <div class="flex flex-col md:flex-row md:items-center justify-between gap-3">
            <div>
              <div class="flex items-center gap-2">
                <h2 class="font-display font-semibold text-[16px] text-text-primary">${escapeHtml(run.name)}</h2>
                <span class="font-mono-tech text-[10px] font-semibold uppercase px-2 py-0.5 rounded bg-accent/10 text-accent">RUNNING</span>
                <span class="font-mono-tech text-[11px] text-text-muted">Run #${run.run_number}</span>
              </div>
              <div class="text-[12.5px] text-text-secondary mt-1">${escapeHtml(run.eta_text)} · Target: ${escapeHtml(run.target_env)}</div>
            </div>
            <div class="flex items-center gap-2">
              <button type="button" data-action="logs" data-run-id="${escapeHtml(run.id)}" class="px-3 py-1.5 bg-background border border-border rounded-lg text-[12.5px] font-medium text-text-primary cursor-pointer">Stream Logs</button>
              <button type="button" data-action="cancel" data-run-id="${escapeHtml(run.id)}" class="px-3 py-1.5 bg-background border border-border rounded-lg text-[12.5px] font-medium text-secondary cursor-pointer">Cancel</button>
            </div>
          </div>
          <div class="w-full bg-surface-container h-1.5 rounded-full overflow-hidden"><div class="bg-primary h-full rounded-full" style="width:${Number(run.progress_pct || 72)}%"></div></div>
        </section>
      `;
    }

    if (run.status === "failed") {
      return `
        <section class="bg-surface border border-border rounded-xl p-5 flex flex-col md:flex-row md:items-center justify-between gap-4">
          <div>
            <div class="flex items-center gap-2">
              <h2 class="font-display font-semibold text-[16px] text-text-primary">${escapeHtml(run.name)}</h2>
              <span class="font-mono-tech text-[10px] font-semibold uppercase px-2 py-0.5 rounded bg-secondary/10 text-secondary">${escapeHtml(run.sentinel_status || "BLOCKED")}</span>
              <span class="font-mono-tech text-[11px] text-text-muted">Run #${run.run_number}</span>
            </div>
            <div class="text-[12.5px] text-text-secondary mt-1">${escapeHtml(run.eta_text)}</div>
          </div>
          <div class="flex items-center gap-2">
            <button type="button" data-action="approve" data-run-id="${escapeHtml(run.id)}" class="px-3.5 py-1.5 bg-primary text-on-primary rounded-lg text-[12.5px] font-medium cursor-pointer">Approve Remedy</button>
            <button type="button" data-action="rollback" data-run-id="${escapeHtml(run.id)}" class="px-3 py-1.5 bg-surface border border-border rounded-lg text-[12.5px] font-medium text-secondary cursor-pointer">Rollback</button>
          </div>
        </section>
      `;
    }

    return `
      <section class="bg-surface border border-border rounded-xl p-5 flex flex-col md:flex-row md:items-center justify-between gap-4">
        <div>
          <div class="flex items-center gap-2">
            <h2 class="font-display font-semibold text-[16px] text-text-primary">${escapeHtml(run.name)}</h2>
            <span class="font-mono-tech text-[10px] font-semibold uppercase px-2 py-0.5 rounded bg-success/10 text-success">PASSED</span>
            <span class="font-mono-tech text-[11px] text-text-muted">Run #${run.run_number}</span>
          </div>
          <div class="text-[12.5px] text-text-secondary mt-1">${escapeHtml(run.eta_text)} · ${escapeHtml(run.target_env)} · <code class="font-mono-tech">${escapeHtml(run.commit_sha)}</code></div>
        </div>
        <div class="flex items-center gap-2">
          <button type="button" data-action="artifacts" data-run-id="${escapeHtml(run.id)}" class="px-3 py-1.5 bg-background border border-border rounded-lg text-[12.5px] font-medium text-text-primary cursor-pointer">Artifacts (${(run.artifacts || []).length})</button>
          <button type="button" data-action="logs" data-run-id="${escapeHtml(run.id)}" class="px-3 py-1.5 bg-background border border-border rounded-lg text-[12.5px] font-medium text-text-primary cursor-pointer">Stream Logs</button>
        </div>
      </section>
    `;
  }).join("");
}

document.getElementById("pipelineFilterChips").addEventListener("click", (e) => {
  const btn = e.target.closest("[data-status-filter]");
  if (!btn) return;
  state.status = btn.dataset.statusFilter;
  loadPipelines();
});

document.getElementById("pipelineEnvSelect").addEventListener("change", (e) => {
  state.environment = e.target.value;
  loadPipelines();
});

document.getElementById("pipelinesList").addEventListener("click", async (e) => {
  const btn = e.target.closest("[data-action]");
  if (!btn) return;
  const { action, runId } = btn.dataset;

  try {
    if (action === "promote") {
      await api.post(`/api/pipelines/${runId}/promote`, {});
      showToast("Canary promoted 100%", "success");
      await loadPipelines();
    } else if (action === "rollback") {
      const ok = await showConfirm({
        title: "Instant Canary Rollback",
        message: "Shift 100% traffic back to previous stable revision immediately?",
        confirmText: "Rollback Now",
        type: "danger",
      });
      if (!ok) return;
      await api.post(`/api/pipelines/${runId}/rollback`, {});
      showToast("Canary rolled back safely", "warning");
      await loadPipelines();
    } else if (action === "approve") {
      await api.post(`/api/pipelines/${runId}/approve`, {});
      showToast("Remedy approved — canary resumed", "success");
      await loadPipelines();
    } else if (action === "cancel") {
      await api.post(`/api/pipelines/${runId}/cancel`, {});
      showToast("Pipeline run cancelled", "info");
      await loadPipelines();
    } else if (action === "logs") {
      const res = await api.get(`/api/pipelines/${runId}/logs`);
      document.getElementById("pipeDrawerKicker").textContent = `RUN #${res.run_number}`;
      document.getElementById("pipeDrawerTitle").textContent = `Stream Logs · ${res.name}`;
      document.getElementById("pipeDrawerBody").innerHTML = `
        <div class="bg-primary text-white/90 rounded-xl p-4 font-mono-tech text-[12px] space-y-1.5 leading-relaxed">
          ${(res.logs || []).map((l) => `<div>${escapeHtml(l)}</div>`).join("")}
        </div>
      `;
      document.getElementById("pipelineDrawer").classList.add("active");
    } else if (action === "artifacts") {
      const res = await api.get(`/api/pipelines/${runId}/artifacts`);
      document.getElementById("pipeDrawerKicker").textContent = `RUN #${res.run_number}`;
      document.getElementById("pipeDrawerTitle").textContent = `Build Artifacts · ${res.name}`;
      document.getElementById("pipeDrawerBody").innerHTML = (res.artifacts || []).length
        ? res.artifacts.map((a) => `
          <div class="p-3.5 bg-background border border-border rounded-lg flex items-center justify-between">
            <div>
              <div class="font-mono-tech text-[12.5px] font-medium text-text-primary">${escapeHtml(a.name)}</div>
              <div class="font-mono-tech text-[11px] text-text-muted mt-0.5">${escapeHtml(a.digest)}</div>
            </div>
            <span class="font-mono-tech text-[11.5px] text-text-secondary">${escapeHtml(a.size)}</span>
          </div>
        `).join("")
        : '<div class="text-[13px] text-text-muted">No artifacts published for this run.</div>';
      document.getElementById("pipelineDrawer").classList.add("active");
    }
  } catch (err) { showToast(err.message, "error"); }
});

document.getElementById("openTriggerRunBtn").addEventListener("click", () => openModal("triggerRunModal"));
document.getElementById("triggerRunForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    const res = await api.post("/api/pipelines/trigger", {
      name: document.getElementById("trigName").value.trim(),
      branch: document.getElementById("trigBranch").value.trim(),
      target_env: document.getElementById("trigEnv").value,
      commit_message: document.getElementById("trigMsg").value.trim(),
    });
    closeModal("triggerRunModal");
    showToast(`Triggered Run #${res.run_number} (${res.name})`, "success");
    await loadPipelines();
  } catch (err) { showToast(err.message, "error"); }
});

document.getElementById("openCanarySettingsBtn").addEventListener("click", async () => {
  try {
    const cfg = await api.get("/api/pipelines/canary-settings");
    document.getElementById("canaryStep").value = cfg.canary_default_step_pct ?? 20;
    document.getElementById("canaryThreshold").value = cfg.canary_error_threshold_pct ?? 1.0;
    document.getElementById("canaryAutoRollback").checked = !!cfg.canary_auto_rollback;
  } catch { /* defaults ok */ }
  openModal("canaryModal");
});

document.getElementById("canaryForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    await api.put("/api/pipelines/canary-settings", {
      canary_default_step_pct: Number(document.getElementById("canaryStep").value),
      canary_error_threshold_pct: Number(document.getElementById("canaryThreshold").value),
      canary_auto_rollback: document.getElementById("canaryAutoRollback").checked,
    });
    closeModal("canaryModal");
    showToast("Canary gate policy updated", "success");
  } catch (err) { showToast(err.message, "error"); }
});

// ─── Jenkins Webhook & SES Modal ────────────────────────────────
async function refreshEmailLogsOnly() {
  try {
    const mailRes = await api.get("/api/pipelines/jenkins/email-logs?limit=25");
    const emails = mailRes?.emails || [];
    const container = document.getElementById("whEmailLogsList");
    if (!emails.length) {
      container.innerHTML = `<div class="p-3 bg-background border border-border rounded-lg text-[12px] text-text-muted">No SES build emails logged yet. Trigger a build or run a check-in test above.</div>`;
      return;
    }
    container.innerHTML = emails.map((em) => {
      const ok = String(em.status || "").toUpperCase().includes("SENT") || String(em.status || "").toUpperCase().includes("SIMULATED");
      return `
        <div class="p-3 bg-background border border-border rounded-lg space-y-1 text-[12px]">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <span class="font-semibold text-text-primary">${escapeHtml(em.subject || `${em.jenkins_job} #${em.build_number}`)}</span>
            <span class="font-mono-tech text-[10px] uppercase px-2 py-0.5 rounded ${ok ? "bg-success/10 text-success" : "bg-secondary/10 text-secondary"}">${escapeHtml(em.status || "LOGGED")} · ${escapeHtml(em.delivered_via || "SES")}</span>
          </div>
          <div class="font-mono-tech text-[11px] text-text-secondary">To: ${escapeHtml((em.recipients || []).join(", ") || "—")} · Job: ${escapeHtml(em.jenkins_job || "—")} #${escapeHtml(String(em.build_number ?? "—"))}</div>
          <div class="font-mono-tech text-[10.5px] text-text-muted">${escapeHtml(formatDate(em.timestamp))}</div>
        </div>
      `;
    }).join("");
  } catch (err) {
    document.getElementById("whEmailLogsList").innerHTML = `<div class="p-3 bg-secondary/10 text-secondary rounded-lg text-[12px]">${escapeHtml(err.message)}</div>`;
  }
}

async function loadWebhookSesModal() {
  try {
    const snip = await api.get("/api/pipelines/jenkins/webhook-snippet");
    document.getElementById("whCheckinUrl").textContent = snip.checkin_url || "/api/pipelines/jenkins/checkin";
    document.getElementById("whReleaseUrl").textContent = snip.release_url || "/api/pipelines/jenkins/release-lock";
    document.getElementById("whSecretBadge").textContent = snip.secret_configured_in_env ? "Env Secret Active" : "Local Sandbox Secret";
    document.getElementById("whGroovySnippet").textContent = snip.groovy_snippet || "";
    const pipeInput = document.getElementById("whTestPipeline");
    if (pipeInput && !pipeInput.value) {
      pipeInput.value = state.selectedPipelineKey || "cart";
    }
    const secInput = document.getElementById("whTestSecret");
    if (secInput && !secInput.value && snip.local_sandbox_default_secret) {
      secInput.value = snip.local_sandbox_default_secret;
    }
  } catch (err) {
    showToast(err.message || "Failed to load Jenkinsfile snippet", "error");
  }
  await refreshEmailLogsOnly();
}

document.getElementById("openWebhookSesBtn")?.addEventListener("click", async () => {
  await loadWebhookSesModal();
  openModal("webhookSesModal");
});

document.getElementById("whRefreshEmailsBtn")?.addEventListener("click", refreshEmailLogsOnly);

document.getElementById("whCopySnippetBtn")?.addEventListener("click", async () => {
  const txt = document.getElementById("whGroovySnippet")?.textContent || "";
  try {
    await navigator.clipboard.writeText(txt);
    showToast("Groovy Jenkinsfile snippet copied", "success");
  } catch {
    showToast("Clipboard unavailable — select snippet manually", "info");
  }
});

document.getElementById("whTestForm")?.addEventListener("submit", async (e) => {
  e.preventDefault();
  const resBox = document.getElementById("whTestResult");
  try {
    const res = await api.post("/api/pipelines/jenkins/checkin", {
      pipeline_key: document.getElementById("whTestPipeline").value.trim() || state.selectedPipelineKey || "cart",
      build_number: Number(document.getElementById("whTestBuildNumber").value || 101),
      secret: document.getElementById("whTestSecret").value.trim(),
    });
    resBox.className = "font-mono-tech text-[11px] p-2 rounded border border-success/40 bg-success/10 text-success break-all";
    resBox.textContent = JSON.stringify(res);
    showToast("Webhook check-in verified", "success");
    await refreshEmailLogsOnly();
  } catch (err) {
    resBox.className = "font-mono-tech text-[11px] p-2 rounded border border-secondary/40 bg-secondary/10 text-secondary break-all";
    resBox.textContent = err.message || "Webhook check-in failed";
  }
});

loadJenkinsStatus();
loadPipelines();
