import {
  api,
  closeModal,
  escapeHtml,
  getUser,
  openModal,
  showToast,
  timeUntil,
} from "./api.js";
import { getActiveCluster, getActiveEnv, initShell } from "./shell.js";

let currentIncident = null;
let currentShellServer = null;

await initShell({
  activePage: "overview",
  onEnvChange: () => loadOverview(),
  onClusterChange: () => loadOverview(),
});

document.querySelectorAll("[data-close-modal]").forEach((btn) => {
  btn.addEventListener("click", () => closeModal(btn.dataset.closeModal));
});
document.querySelectorAll(".op-modal-overlay").forEach((ov) => {
  ov.addEventListener("click", (e) => {
    if (e.target === ov) ov.classList.remove("active");
  });
});
document.getElementById("closeDrawerBtn")?.addEventListener("click", () => {
  document.getElementById("overviewDrawer").classList.remove("active");
});
document.getElementById("overviewDrawer")?.addEventListener("click", (e) => {
  if (e.target.id === "overviewDrawer") e.currentTarget.classList.remove("active");
});

async function loadOverview() {
  const cluster = getActiveCluster();
  const env = getActiveEnv();
  const clusterParam = cluster && cluster !== "all" ? `cluster=${encodeURIComponent(cluster)}` : "";

  try {
    const [summary, servers, pipelinesResp, workflowsResp, incidentsResp, metricsResp] = await Promise.all([
      api.get(`/api/servers/summary?env_scope=${encodeURIComponent(env)}${clusterParam ? "&" + clusterParam : ""}`),
      api.get(`/api/servers${clusterParam ? "?" + clusterParam : ""}`),
      api.get(`/api/pipelines`),
      api.get(`/api/workflows`),
      api.get(`/api/ai-doctor/incidents`),
      api.get(`/api/metrics/overview`),
    ]);

    renderMetricsStrip(metricsResp || {});
    renderSentinelBanner(incidentsResp?.incidents || []);
    renderFleetGrid(servers || [], summary || {});
    renderPipelines(pipelinesResp || {});
    renderWorkflows(workflowsResp || {});
  } catch (err) {
    showToast(err.message || "Failed to load dashboard overview", "error");
  }
}

function renderMetricsStrip(m) {
  const cw = m.cloudwatch || {};
  const fleet = m.fleet_cost || {};
  const ddb = m.dynamodb || {};
  const inbuilt = m.xenon_inbuilt_cost || {};
  const ce = m.cost_explorer || {};
  const byEnv = fleet.by_environment || {};

  const mtdTotal = ce.mtd_total_usd ?? fleet.mtd_estimated_usd ?? 0;
  const devMtd = fleet.mtd_dev_usd ?? (byEnv.DEV?.mtd_usd || 0);
  const uatMtd = fleet.mtd_uat_usd ?? (byEnv.UAT?.mtd_usd || 0);
  const devUatSum = Math.max(0.01, devMtd + uatMtd);
  const devPct = Math.round((devMtd / devUatSum) * 100);

  const elMtd = document.getElementById("ovMtdTotal");
  if (elMtd) elMtd.textContent = `$${Number(mtdTotal).toFixed(2)}`;
  const elSav = document.getElementById("ovSavingsBadge");
  if (elSav) elSav.textContent = `-$${Math.round(fleet.monthly_savings_usd || 0)} (${fleet.savings_pct || 0}%)`;
  const elCeSrc = document.getElementById("ovCeSource");
  if (elCeSrc) elCeSrc.textContent = `${ce.source === "aws_cost_explorer_live" ? "Live Cost Explorer" : "AWS ap-south-1 Rate Engine"} · ${ce.period_start || "MTD"}`;

  const elDev = document.getElementById("ovDevMtd");
  const elUat = document.getElementById("ovUatMtd");
  if (elDev) elDev.textContent = `$${Number(devMtd).toFixed(2)}`;
  if (elUat) elUat.textContent = `$${Number(uatMtd).toFixed(2)}`;
  const devBar = document.getElementById("ovDevBar");
  const uatBar = document.getElementById("ovUatBar");
  if (devBar) devBar.style.width = `${devPct}%`;
  if (uatBar) uatBar.style.width = `${100 - devPct}%`;
  const splitLbl = document.getElementById("ovEnvSplitLabel");
  if (splitLbl) splitLbl.innerHTML = `<span>DEV (${byEnv.DEV?.nodes ?? 0} nodes · ${devPct}%)</span><span>UAT (${byEnv.UAT?.nodes ?? 0} nodes · ${100 - devPct}%)</span>`;

  const top = cw.top_cpu_server;
  const elTopPct = document.getElementById("ovTopCpuPct");
  const elTopEnv = document.getElementById("ovTopCpuEnv");
  const elTopName = document.getElementById("ovTopCpuName");
  if (top) {
    if (elTopPct) elTopPct.textContent = `${top.cpu_pct}%`;
    if (elTopEnv) elTopEnv.textContent = top.environment || "UAT";
    if (elTopName) elTopName.textContent = `${top.display_name} · RAM ${top.ram_pct}%`;
  } else {
    if (elTopPct) elTopPct.textContent = "0%";
    if (elTopName) elTopName.textContent = "No running nodes";
  }

  const elDdb = document.getElementById("ovDdbUsed");
  if (elDdb) elDdb.textContent = `${Number(ddb.used_mb ?? 0.04).toFixed(2)} MB`;
  const barPct = Math.max(1, Math.min(100, (ddb.free_tier_pct || 0.01) * 100));
  const elDdbBar = document.getElementById("ovDdbBar");
  if (elDdbBar) elDdbBar.style.width = `${barPct}%`;
  const elInb = document.getElementById("ovInbuiltCost");
  if (elInb) elInb.textContent = `${Number(inbuilt.monthly_usd ?? 1.32).toFixed(2)}`;

  // CPU Leaderboard
  const badge = document.getElementById("ovCwCpuBadge");
  if (badge) badge.textContent = `Fleet avg: ${cw.avg_cpu_pct ?? 0}% · ${cw.total_vcpu ?? 0} vCPU`;
  const lb = document.getElementById("ovCpuLeaderboard");
  if (lb) {
    const list = cw.cpu_leaderboard || [];
    lb.innerHTML = list.length ? list.map((s, idx) => {
      const hot = s.cpu_pct >= 65;
      const barCol = hot ? "bg-secondary" : (s.cpu_pct >= 40 ? "bg-accent" : "bg-primary");
      return `
        <div class="flex items-center gap-3">
          <span class="font-mono-tech text-[11px] text-text-muted w-4">#${idx + 1}</span>
          <div class="flex-1 min-w-0">
            <div class="flex items-center justify-between text-[12px] mb-1">
              <span class="font-medium text-text-primary truncate">${escapeHtml(s.display_name)} <span class="font-mono-tech text-[10px] text-text-muted">(${escapeHtml(s.environment)} · ${escapeHtml(s.type)})</span></span>
              <span class="font-mono-tech font-semibold ${hot ? "text-secondary" : "text-text-primary"}">${s.cpu_pct}% CPU</span>
            </div>
            <div class="w-full h-1.5 bg-surface-container rounded-full overflow-hidden">
              <div class="${barCol} h-full rounded-full" style="width:${Math.min(100, s.cpu_pct)}%"></div>
            </div>
          </div>
        </div>
      `;
    }).join("") : '<div class="text-[12.5px] text-text-muted py-3">All instances hibernated</div>';
  }

  // Env Spend Breakdown
  const proj = document.getElementById("ovProjectedMonth");
  if (proj) proj.textContent = `Proj: $${Math.round(fleet.monthly_actual_spend_usd || 0)}/mo`;
  const envList = document.getElementById("ovEnvCostList");
  if (envList) {
    const rows = [
      { key: "UAT", color: "bg-primary", label: "UAT Environment" },
      { key: "DEV", color: "bg-accent", label: "DEV Environment" },
      { key: "PREVIEW", color: "bg-success", label: "Preview / Ephemeral" },
      { key: "PROD", color: "bg-secondary", label: "Production" },
    ];
    envList.innerHTML = rows.map((r) => {
      const d = byEnv[r.key] || { nodes: 0, mtd_usd: 0, share_pct: 0, monthly_projected_usd: 0 };
      if (d.nodes === 0 && r.key === "PROD") return "";
      return `
        <div>
          <div class="flex items-center justify-between text-[12px] mb-1">
            <span class="font-medium text-text-primary">${r.label} <span class="font-mono-tech text-[10px] text-text-muted">(${d.nodes})</span></span>
            <span class="font-mono-tech font-semibold text-text-primary">$${Number(d.mtd_usd).toFixed(2)} <span class="text-text-muted font-normal">MTD</span></span>
          </div>
          <div class="w-full h-1.5 bg-surface-container rounded-full overflow-hidden">
            <div class="${r.color} h-full rounded-full" style="width:${Math.max(2, d.share_pct)}%"></div>
          </div>
        </div>
      `;
    }).join("");
  }
}

function renderSentinelBanner(incidents) {
  const openCritical = incidents.find((i) => i.status === "open" && i.severity === "critical")
    || incidents.find((i) => i.status === "open");
  const banner = document.getElementById("aiSentinelBanner");
  const subtitle = document.getElementById("overviewSubtitle");
  const openCount = incidents.filter((i) => i.status === "open").length;

  if (openCount === 0) {
    subtitle.innerHTML = `All clusters healthy · <span class="text-success font-medium">0 pending AI anomalies</span>`;
  } else {
    subtitle.innerHTML = `All clusters healthy · <span class="text-secondary font-medium">${openCount} proactive AI recommendation${openCount > 1 ? "s" : ""}</span> awaiting approval`;
  }

  if (!openCritical) {
    banner.classList.add("hidden");
    currentIncident = null;
    return;
  }

  currentIncident = openCritical;
  banner.classList.remove("hidden");
  document.getElementById("sentinelAgo").textContent = `· ${openCritical.detected_ago || "2 mins ago"}`;
  document.getElementById("sentinelTitle").innerHTML =
    `${escapeHtml(openCritical.title)} on <code class="font-mono-tech text-[14px] bg-background border border-border px-1.5 py-0.5 rounded">${escapeHtml(openCritical.service)}</code>`;
  document.getElementById("sentinelSummary").textContent = openCritical.rca_explanation || openCritical.summary;
  const snippet = (openCritical.log_snippets && openCritical.log_snippets[0]) || {};
  document.getElementById("sentinelLogTs").textContent = snippet.ts || "10:42:08.411";
  document.getElementById("sentinelLogMsg").textContent = snippet.msg || openCritical.summary;
  document.getElementById("sentinelTriageRef").textContent = `Auto-triage #${openCritical.id}`;
  document.getElementById("applyAiBtnLabel").textContent = openCritical.short_remedy_label || "Apply Remedy";
  document.getElementById("rawLogsLink").href = `logs.html?q=${encodeURIComponent(openCritical.service)}`;
}

function renderFleetGrid(servers, summary) {
  const grid = document.getElementById("overviewFleetGrid");
  document.getElementById("overviewActiveNodesBadge").textContent = `${summary.active_count ?? 0} Active · ${summary.hibernated_count ?? 0} Hibernated`;

  const preferredOrder = ["uat-api-core", "dev-frontend-sandbox", "uat-worker-async"];
  const sorted = [...servers].sort((a, b) => {
    const ia = preferredOrder.indexOf(a.display_name);
    const ib = preferredOrder.indexOf(b.display_name);
    if (ia !== -1 && ib !== -1) return ia - ib;
    if (ia !== -1) return -1;
    if (ib !== -1) return 1;
    return 0;
  });

  const nodes = sorted.slice(0, 3);
  const cardsHtml = nodes.map((srv) => {
    const isRunning = srv.status === "running" || srv.status === "available" || srv.status === "pending";
    const ttlStr = srv.active_extension?.extended_until ? timeUntil(srv.active_extension.extended_until) : "02h 00m";

    if (!isRunning) {
      return `
        <div class="bg-surface border border-border rounded-xl p-4 flex flex-col justify-between gap-4" data-srv-id="${escapeHtml(srv.id)}">
          <div>
            <div class="flex items-start justify-between mb-3">
              <div>
                <span class="font-mono-tech text-[10px] font-semibold uppercase text-text-muted">○ HIBERNATED</span>
                <h3 class="font-display font-semibold text-[15px] text-text-primary mt-0.5">${escapeHtml(srv.display_name)}</h3>
                <p class="font-mono-tech text-[11px] text-text-muted">${escapeHtml(srv.region)} · ${escapeHtml(srv.instance_class)}</p>
              </div>
              <label class="relative inline-flex items-center cursor-pointer">
                <input data-action="toggle-power" data-srv-id="${escapeHtml(srv.id)}" class="sr-only peer" type="checkbox" />
                <div class="w-9 h-5 bg-border rounded-full peer peer-checked:bg-primary after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-4 after:w-4 after:transition-all peer-checked:after:translate-x-4"></div>
              </label>
            </div>
            <div class="bg-background border border-border-subtle rounded-lg px-3 py-2 flex items-center justify-between mb-3">
              <div>
                <div class="font-mono-tech text-[10px] uppercase text-text-muted">Idle Stopped</div>
                <div class="font-mono-tech text-[13px] font-semibold text-text-primary">${escapeHtml(srv.idle_ago_text || "3h 40m ago")}</div>
              </div>
              <span class="font-mono-tech text-[11px] font-semibold text-success">+$${Number(srv.saved_today || 14.20).toFixed(2)} saved</span>
            </div>
            <div class="space-y-2 font-mono-tech text-[11px] opacity-55">
              <div><div class="flex justify-between text-text-secondary mb-1"><span>CPU</span><span>0.0%</span></div><div class="w-full bg-surface-container h-1.5 rounded-full"></div></div>
              <div><div class="flex justify-between text-text-secondary mb-1"><span>RAM</span><span>0.0%</span></div><div class="w-full bg-surface-container h-1.5 rounded-full"></div></div>
            </div>
          </div>
          <div class="pt-2 border-t border-border-subtle">
            <button type="button" data-action="wake-srv" data-srv-id="${escapeHtml(srv.id)}" class="w-full py-1.5 bg-primary hover:bg-primary-hover text-on-primary rounded-lg text-[12px] font-medium cursor-pointer">Power On (Wake Up)</button>
          </div>
        </div>
      `;
    }

    return `
      <div class="bg-surface border border-border rounded-xl p-4 flex flex-col justify-between gap-4" data-srv-id="${escapeHtml(srv.id)}">
        <div>
          <div class="flex items-start justify-between mb-3">
            <div>
              <span class="font-mono-tech text-[10px] font-semibold uppercase text-success">● RUNNING</span>
              <h3 class="font-display font-semibold text-[15px] text-text-primary mt-0.5">${escapeHtml(srv.display_name)}</h3>
              <p class="font-mono-tech text-[11px] text-text-muted">${escapeHtml(srv.region)} · ${escapeHtml(srv.instance_class)}</p>
            </div>
            <label class="relative inline-flex items-center cursor-pointer">
              <input checked data-action="toggle-power" data-srv-id="${escapeHtml(srv.id)}" class="sr-only peer" type="checkbox" />
              <div class="w-9 h-5 bg-border rounded-full peer peer-checked:bg-primary after:content-[''] after:absolute after:top-[2px] after:left-[2px] after:bg-white after:rounded-full after:h-4 after:w-4 after:transition-all peer-checked:after:translate-x-4"></div>
            </label>
          </div>
          <div class="bg-background border border-border-subtle rounded-lg px-3 py-2 flex items-center justify-between mb-3">
            <div>
              <div class="font-mono-tech text-[10px] uppercase text-text-muted">Auto-TTL Left</div>
              <div class="font-mono-tech text-[13px] font-semibold text-text-primary">${escapeHtml(ttlStr)}</div>
            </div>
            <button type="button" data-action="extend-2h" data-srv-id="${escapeHtml(srv.id)}" class="extend-btn px-2 py-1 bg-surface border border-border hover:border-primary rounded text-[11px] font-mono-tech font-medium cursor-pointer">+2h</button>
          </div>
          <div class="space-y-2 font-mono-tech text-[11px]">
            <div>
              <div class="flex justify-between text-text-secondary mb-1"><span>CPU</span><span class="text-text-primary">${Number(srv.cpu_pct)}%</span></div>
              <div class="w-full bg-surface-container h-1.5 rounded-full"><div class="bg-primary h-full rounded-full" style="width:${Number(srv.cpu_pct)}%"></div></div>
            </div>
            <div>
              <div class="flex justify-between text-text-secondary mb-1"><span>RAM</span><span class="text-text-primary">${Number(srv.ram_pct)}%</span></div>
              <div class="w-full bg-surface-container h-1.5 rounded-full"><div class="bg-accent h-full rounded-full" style="width:${Number(srv.ram_pct)}%"></div></div>
            </div>
          </div>
        </div>
        <div class="flex gap-2 pt-2 border-t border-border-subtle">
          <button type="button" data-action="restart-srv" data-srv-id="${escapeHtml(srv.id)}" class="flex-1 py-1.5 bg-background hover:bg-surface-container border border-border rounded-lg text-[12px] font-medium text-text-primary cursor-pointer">Restart</button>
          <button type="button" data-action="open-shell" data-srv-id="${escapeHtml(srv.id)}" data-srv-name="${escapeHtml(srv.display_name)}" class="px-2.5 py-1.5 bg-background hover:bg-surface-container border border-border rounded-lg text-text-secondary hover:text-text-primary cursor-pointer" title="SSM Shell">
            <span class="material-symbols-outlined text-[15px]">terminal</span>
          </button>
        </div>
      </div>
    `;
  }).join("");

  const goalPct = summary.goal_pct ?? 88;
  const finopsCard = `
    <div class="bg-surface border border-border rounded-xl p-4 flex flex-col justify-between gap-4">
      <div>
        <div class="font-mono-tech text-[10px] uppercase tracking-wider text-text-muted mb-1">BUDGET EFFICIENCY</div>
        <h3 class="font-display font-semibold text-[16px] text-text-primary mb-1">Auto-Sleep Target</h3>
        <p class="text-[12.5px] text-text-secondary mb-4">Scheduled hibernation progress toward monthly FinOps goal.</p>
        <div class="bg-background border border-border-subtle rounded-lg p-3 space-y-2">
          <div class="flex justify-between items-center text-[12.5px]">
            <span class="text-text-secondary">Monthly Goal</span>
            <span class="font-mono-tech font-semibold text-text-primary">$${Number(summary.goal_usd || 2100).toLocaleString()}</span>
          </div>
          <div class="w-full bg-border h-2 rounded-full overflow-hidden flex">
            <div class="bg-primary h-full" style="width: ${Math.min(82, Math.max(20, goalPct - 14))}%"></div>
            <div class="bg-accent h-full" style="width: 14%"></div>
          </div>
          <div class="flex justify-between font-mono-tech text-[10.5px] text-text-muted">
            <span>Idle Avoided: ${summary.avoided_idle_hours ?? 1836}h</span>
            <span class="text-text-primary">${goalPct}% Reached</span>
          </div>
        </div>
      </div>
      <div class="flex items-center justify-between pt-2 border-t border-border-subtle text-[12px]">
        <span class="text-text-secondary">Orphan Volumes Cleaned</span>
        <span class="font-mono-tech font-semibold text-text-primary">${summary.orphan_volumes_cleaned ?? 19} items</span>
      </div>
    </div>
  `;

  grid.innerHTML = cardsHtml + finopsCard;
}

function renderPipelines(data) {
  const runs = data.runs || [];
  const summary = data.summary || {};
  document.getElementById("overviewAvgBuild").textContent = summary.avg_build_time || "3m 48s";
  document.getElementById("overviewSuccessRate").textContent = `${summary.success_rate_pct || 98.4}%`;

  const picked = [
    runs.find((r) => r.status === "passed") || runs[0],
    runs.find((r) => r.status === "running") || runs[1],
    runs.find((r) => r.status === "failed") || runs[2],
  ].filter(Boolean);

  const list = document.getElementById("overviewPipelinesList");
  list.innerHTML = picked.map((run) => {
    if (run.status === "running") {
      return `
        <div class="p-3.5 bg-background border border-border-subtle rounded-lg space-y-2">
          <div class="flex items-center justify-between gap-3">
            <div>
              <div class="font-mono-tech text-[12.5px] font-medium text-text-primary">${escapeHtml(run.name)} <span class="text-text-muted">#${run.run_number}</span></div>
              <div class="text-[12px] text-text-secondary mt-0.5"><span class="text-accent font-medium">${escapeHtml(run.eta_text)}</span></div>
            </div>
            <button type="button" data-action="stream-logs" data-run-id="${escapeHtml(run.id)}" class="px-3 py-1 bg-surface border border-border hover:bg-surface-container rounded-md text-[12px] font-medium text-text-primary cursor-pointer">Stream Logs</button>
          </div>
          <div class="w-full bg-border h-1.5 rounded-full overflow-hidden">
            <div class="bg-primary h-full rounded-full" style="width: ${Number(run.progress_pct || 72)}%"></div>
          </div>
        </div>
      `;
    }
    if (run.status === "failed") {
      return `
        <div class="p-3.5 bg-background border border-border-subtle rounded-lg flex items-center justify-between gap-3">
          <div>
            <div class="font-mono-tech text-[12.5px] font-medium text-text-primary">${escapeHtml(run.name)} <span class="text-text-muted">#${run.run_number}</span></div>
            <div class="text-[12px] text-text-secondary mt-0.5"><span class="text-secondary font-medium">${escapeHtml(run.sentinel_status || "Health check unstable")}</span></div>
          </div>
          <div class="flex items-center gap-1.5">
            <button type="button" data-action="approve-run" data-run-id="${escapeHtml(run.id)}" class="px-2.5 py-1 bg-primary text-on-primary rounded-md text-[12px] font-medium cursor-pointer">Approve</button>
            <button type="button" data-action="rollback-run" data-run-id="${escapeHtml(run.id)}" class="px-2.5 py-1 bg-surface border border-border rounded-md text-[12px] font-medium text-text-secondary cursor-pointer">Rollback</button>
          </div>
        </div>
      `;
    }
    return `
      <div class="p-3.5 bg-background border border-border-subtle rounded-lg flex items-center justify-between gap-3">
        <div>
          <div class="font-mono-tech text-[12.5px] font-medium text-text-primary">${escapeHtml(run.name)} <span class="text-text-muted">#${run.run_number}</span></div>
          <div class="text-[12px] text-text-secondary mt-0.5"><span class="text-success font-medium">${escapeHtml(run.eta_text || "Passed")}</span> · Commit <code class="font-mono-tech">${escapeHtml(run.commit_sha)}</code></div>
        </div>
        <button type="button" data-action="view-artifacts" data-run-id="${escapeHtml(run.id)}" class="px-3 py-1 bg-surface border border-border hover:bg-surface-container rounded-md text-[12px] font-medium text-text-primary cursor-pointer">Artifacts</button>
      </div>
    `;
  }).join("");
}

function renderWorkflows(data) {
  const sprint = data.sprint || {};
  const issues = data.issues || [];
  document.getElementById("overviewSprintBadge").textContent = sprint.name || "Sprint 24-B";

  const picked = [
    issues.find((i) => i.key === "OPS-318") || issues[0],
    issues.find((i) => i.key === "OPS-324") || issues[1],
    issues.find((i) => i.assignee === "Unassigned") || issues[2],
  ].filter(Boolean);

  const list = document.getElementById("overviewIssuesList");
  list.innerHTML = picked.map((iss) => {
    const isHigh = iss.priority.includes("HIGH");
    const isUnassigned = !iss.assignee || iss.assignee === "Unassigned";
    const statusLabel = iss.status === "uat" ? "In Review" : iss.status === "in_dev" ? "In Progress" : iss.status === "done" ? "Done" : "To Do";

    return `
      <div class="p-3.5 bg-background border border-border-subtle rounded-lg space-y-2">
        <div class="flex items-center justify-between font-mono-tech text-[11px]">
          <span class="font-semibold ${isHigh ? "text-secondary" : isUnassigned ? "text-text-muted" : "text-text-primary"}">${escapeHtml(iss.key)} · ${escapeHtml(iss.priority.replace(/^P\d\s+/, ""))}</span>
          <span class="text-text-secondary">${escapeHtml(statusLabel)}</span>
        </div>
        <div class="text-[13px] font-medium text-text-primary">${escapeHtml(iss.title)}</div>
        <div class="flex items-center justify-between text-[11.5px] text-text-secondary">
          <span>${escapeHtml(iss.assignee)}</span>
          ${isUnassigned
            ? `<button type="button" data-action="claim-issue" data-issue-id="${escapeHtml(iss.id)}" class="text-text-primary font-medium hover:underline cursor-pointer">Claim →</button>`
            : `<code class="font-mono-tech text-text-primary">${escapeHtml(iss.branch)}</code>`}
        </div>
      </div>
    `;
  }).join("");
}

document.getElementById("overviewFleetGrid").addEventListener("change", async (e) => {
  const toggle = e.target.closest("[data-action='toggle-power']");
  if (!toggle) return;
  const srvId = toggle.dataset.srvId;
  try {
    if (toggle.checked) {
      await api.post(`/api/servers/${srvId}/start`, {});
      showToast("Node powered on (+2h TTL)", "success");
    } else {
      await api.post(`/api/servers/${srvId}/stop`, {});
      showToast("Node hibernated cleanly", "info");
    }
    await loadOverview();
  } catch (err) {
    showToast(err.message, "error");
    await loadOverview();
  }
});

document.getElementById("overviewFleetGrid").addEventListener("click", async (e) => {
  const btn = e.target.closest("[data-action]");
  if (!btn) return;
  const action = btn.dataset.action;
  const srvId = btn.dataset.srvId;

  try {
    if (action === "extend-2h") {
      const res = await api.post(`/api/servers/${srvId}/extend`, { hours: 2, reason: "Dashboard +2h quick extend" });
      showToast(res.message || "Extended by +2h", "success");
      await loadOverview();
    } else if (action === "wake-srv") {
      await api.post(`/api/servers/${srvId}/start`, {});
      showToast("Node woken up (+2h TTL)", "success");
      await loadOverview();
    } else if (action === "restart-srv") {
      const res = await api.post(`/api/servers/${srvId}/restart`, {});
      showToast(res.message || "Restart triggered", "info");
    } else if (action === "open-shell") {
      currentShellServer = { id: srvId, name: btn.dataset.srvName };
      document.getElementById("shellTitle").textContent = `SSM Shell · ${currentShellServer.name}`;
      document.getElementById("shellOutput").textContent = `Connected to ${currentShellServer.name} via Xenon SSM.\nType 'help' or run 'uptime', 'free -m', 'redis-cli info'.\n\n`;
      openModal("shellModal");
      document.getElementById("shellInput").focus();
    }
  } catch (err) {
    showToast(err.message, "error");
  }
});

document.getElementById("overviewPipelinesList").addEventListener("click", async (e) => {
  const btn = e.target.closest("[data-action]");
  if (!btn) return;
  const { action, runId } = btn.dataset;
  try {
    if (action === "approve-run") {
      await api.post(`/api/pipelines/${runId}/approve`, {});
      showToast("Pipeline approved & canary resumed", "success");
      await loadOverview();
    } else if (action === "rollback-run") {
      await api.post(`/api/pipelines/${runId}/rollback`, {});
      showToast("Canary rolled back safely", "warning");
      await loadOverview();
    } else if (action === "stream-logs") {
      const res = await api.get(`/api/pipelines/${runId}/logs`);
      document.getElementById("drawerKicker").textContent = `PIPELINE #${res.run_number}`;
      document.getElementById("drawerTitle").textContent = `Stream Logs · ${res.name}`;
      document.getElementById("drawerBody").innerHTML = `
        <div class="bg-primary text-white/90 rounded-xl p-4 font-mono-tech text-[12px] space-y-1.5 leading-relaxed">
          ${(res.logs || []).map((l) => `<div>${escapeHtml(l)}</div>`).join("")}
        </div>
      `;
      document.getElementById("overviewDrawer").classList.add("active");
    } else if (action === "view-artifacts") {
      const res = await api.get(`/api/pipelines/${runId}/artifacts`);
      document.getElementById("drawerKicker").textContent = `PIPELINE #${res.run_number}`;
      document.getElementById("drawerTitle").textContent = `Artifacts · ${res.name}`;
      document.getElementById("drawerBody").innerHTML = (res.artifacts || []).length
        ? res.artifacts.map((a) => `
          <div class="p-3.5 bg-background border border-border rounded-lg flex items-center justify-between">
            <div>
              <div class="font-mono-tech text-[12.5px] font-medium text-text-primary">${escapeHtml(a.name)}</div>
              <div class="font-mono-tech text-[11px] text-text-muted mt-0.5">${escapeHtml(a.digest)}</div>
            </div>
            <span class="font-mono-tech text-[11.5px] text-text-secondary">${escapeHtml(a.size)}</span>
          </div>
        `).join("")
        : '<div class="text-[13px] text-text-muted">No build artifacts attached.</div>';
      document.getElementById("overviewDrawer").classList.add("active");
    }
  } catch (err) {
    showToast(err.message, "error");
  }
});

document.getElementById("overviewIssuesList").addEventListener("click", async (e) => {
  const btn = e.target.closest("[data-action='claim-issue']");
  if (!btn) return;
  const user = getUser();
  try {
    await api.patch(`/api/workflows/issues/${btn.dataset.issueId}`, {
      assignee: user?.display_name || user?.username || "Rohith Kumar",
    });
    showToast("Sprint issue assigned to you", "success");
    await loadOverview();
  } catch (err) {
    showToast(err.message, "error");
  }
});

document.getElementById("quick-extend-all").addEventListener("click", async () => {
  try {
    const res = await api.post("/api/servers/bulk/extend", { hours: 2 });
    showToast(res.message || "Extended all active nodes by +2h", "success");
    await loadOverview();
  } catch (err) {
    showToast(err.message, "error");
  }
});

document.getElementById("apply-ai-btn").addEventListener("click", async () => {
  if (!currentIncident) return;
  try {
    await api.post(`/api/ai-doctor/incidents/${currentIncident.id}/remediate`, {});
    showToast(`Applied AI remedy for #${currentIncident.id}`, "success");
    await loadOverview();
  } catch (err) {
    showToast(err.message, "error");
  }
});

document.getElementById("dismiss-alert-btn").addEventListener("click", async () => {
  if (!currentIncident) return;
  try {
    await api.post(`/api/ai-doctor/incidents/${currentIncident.id}/dismiss`, {});
    showToast("Anomaly alert dismissed", "info");
    await loadOverview();
  } catch (err) {
    showToast(err.message, "error");
  }
});

document.getElementById("openNewEnvBtn").addEventListener("click", () => openModal("newEnvModal"));
document.getElementById("newEnvForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    await api.post("/api/servers", {
      display_name: document.getElementById("newEnvName").value.trim(),
      instance_id: document.getElementById("newEnvId").value.trim(),
      type: document.getElementById("newEnvType").value,
      environment: document.getElementById("newEnvTier").value,
      region: document.getElementById("newEnvRegion").value.trim(),
      branch: document.getElementById("newEnvBranch").value.trim(),
      squad: document.getElementById("newEnvSquad").value.trim(),
    });
    closeModal("newEnvModal");
    showToast("New ephemeral environment launched (+2h TTL)", "success");
    e.target.reset();
    await loadOverview();
  } catch (err) {
    showToast(err.message, "error");
  }
});

document.getElementById("openNewIssueBtn").addEventListener("click", () => openModal("newIssueModal"));
document.getElementById("newIssueForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    const res = await api.post("/api/workflows/issues", {
      title: document.getElementById("newIssueTitle").value.trim(),
      epic: document.getElementById("newIssueEpic").value,
      priority: document.getElementById("newIssuePriority").value,
      branch: document.getElementById("newIssueBranch").value.trim(),
      points: Number(document.getElementById("newIssuePoints").value || 3),
    });
    closeModal("newIssueModal");
    showToast(`Created ${res.key} in Sprint 24-B`, "success");
    e.target.reset();
    await loadOverview();
  } catch (err) {
    showToast(err.message, "error");
  }
});

document.getElementById("shellForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  if (!currentShellServer) return;
  const input = document.getElementById("shellInput");
  const out = document.getElementById("shellOutput");
  const cmd = input.value.trim();
  if (!cmd) return;
  input.value = "";
  out.textContent += `$ ${cmd}\n`;
  try {
    const res = await api.post(`/api/servers/${currentShellServer.id}/shell`, { command: cmd });
    out.textContent += `${res.output}\n\n`;
  } catch (err) {
    out.textContent += `error: ${err.message}\n\n`;
  }
  out.scrollTop = out.scrollHeight;
});

loadOverview();
