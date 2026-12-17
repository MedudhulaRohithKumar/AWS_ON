import {
  api,
  closeModal,
  debounce,
  escapeHtml,
  hasPermission,
  isAdmin,
  openModal,
  showConfirm,
  showToast,
  timeUntil,
} from "./api.js";
import { getActiveCluster, initShell, setActiveCluster } from "./shell.js";

const urlParams = new URLSearchParams(window.location.search);
const state = {
  environment: "ALL",
  status: "all",
  squad: "all",
  cluster: getActiveCluster() || "all",
  q: urlParams.get("q") || "",
};

let customExtendTarget = null;
let shellTarget = null;

await initShell({
  activePage: "servers",
  onClusterChange: (val) => {
    state.cluster = val || "all";
    document.getElementById("fleetClusterFilter").value = state.cluster;
    updateBreadcrumb();
    loadFleet();
  },
  onSearch: (q) => {
    state.q = q;
    document.getElementById("fleetSearchInput").value = q;
    loadFleet();
  },
});

if (state.q) {
  document.getElementById("fleetSearchInput").value = state.q;
}
document.getElementById("fleetClusterFilter").value = state.cluster;

if (!hasPermission("servers.control")) {
  document.getElementById("fleetExtendAllBtn")?.classList.add("hidden");
  document.getElementById("fleetHibernateAllBtn")?.classList.add("hidden");
  document.getElementById("openSpinUpBtn")?.classList.add("hidden");
}

function updateBreadcrumb() {
  const c = state.cluster === "all" ? "us-east-k8s-staging" : state.cluster;
  document.getElementById("fleetBreadcrumbCluster").textContent = `cluster/${c}`;
}

// Wire close modal listeners
document.querySelectorAll("[data-close-modal]").forEach((btn) => {
  btn.addEventListener("click", () => closeModal(btn.dataset.closeModal));
});
document.querySelectorAll(".op-modal-overlay").forEach((ov) => {
  ov.addEventListener("click", (e) => {
    if (e.target === ov) ov.classList.remove("active");
  });
});

async function loadFleet() {
  const params = new URLSearchParams();
  if (state.environment !== "ALL") params.set("environment", state.environment);
  if (state.status !== "all") params.set("status", state.status);
  if (state.squad !== "all") params.set("squad", state.squad);
  if (state.cluster !== "all") params.set("cluster", state.cluster);
  if (state.q.trim()) params.set("q", state.q.trim());

  const summaryParams = state.cluster !== "all" ? `?cluster=${encodeURIComponent(state.cluster)}` : "";

  try {
    const [summary, servers] = await Promise.all([
      api.get(`/api/servers/summary${summaryParams}`),
      api.get(`/api/servers?${params.toString()}`),
    ]);
    renderKpis(summary || {});
    renderEnvCounts(summary?.counts_by_env || {});
    renderServersList(servers || []);
  } catch (err) {
    showToast(err.message || "Failed to load fleet", "error");
  }
}

function renderKpis(s) {
  const active = s.active_count ?? 0;
  const total = s.total_count ?? 0;
  const hibernated = s.hibernated_count ?? 0;
  const pct = total ? Math.round((active / total) * 100) : 0;

  document.getElementById("kpiActiveCount").textContent = String(active);
  document.getElementById("kpiTotalLabel").textContent = `/ ${total} pods active`;
  document.getElementById("kpiHibernatedSub").textContent = `${hibernated} hibernating safely ($0 waste)`;
  document.getElementById("kpiFleetBar").style.width = `${pct}%`;

  document.getElementById("kpiFinopsSaved").textContent = `$${Number(s.monthly_finops_saved || 2480).toLocaleString()}`;
  document.getElementById("kpiIdleHours").textContent = `Avoided ${Number(s.avoided_idle_hours || 1840).toLocaleString()} pod idle hours`;
  document.getElementById("kpiForecastBurn").textContent = `Forecast burn: $${Number(s.forecast_burn || 840).toLocaleString()}/mo`;

  const medMin = Number(s.median_ttl_min || 225);
  const mh = Math.floor(medMin / 60);
  const mm = medMin % 60;
  document.getElementById("kpiMedianTtl").textContent = `${String(mh).padStart(2, "0")}h ${String(mm).padStart(2, "0")}m`;
  document.getElementById("kpiAutoSleep").textContent = `Zero-touch auto-sleep: ${s.auto_sleep_utc || "19:00"} UTC`;
  document.getElementById("kpiNextExpiry").textContent = s.next_expiry_min ? `Next expiry in ${s.next_expiry_min}m` : "No pending expiry";

  document.getElementById("kpiCpuAvg").textContent = `${s.avg_cpu_pct ?? 34}%`;
  document.getElementById("kpiRamAvg").textContent = `${s.avg_ram_pct ?? 52}%`;
  document.getElementById("kpiCapacityMeta").textContent = `${s.total_vcpu || 128} vCPU · ${s.total_ram_gb || 384} GiB RAM`;
}

function renderEnvCounts(counts) {
  const btns = document.querySelectorAll("[data-env-tab]");
  btns.forEach((btn) => {
    const tab = btn.dataset.envTab;
    const labelMap = {
      ALL: `All (${counts.all ?? 0})`,
      UAT: `UAT (${counts.UAT ?? 0})`,
      DEV: `Dev (${counts.DEV ?? 0})`,
      PREVIEW: `Preview PRs (${counts.PREVIEW ?? 0})`,
    };
    btn.textContent = labelMap[tab] || tab;
    const isActive = state.environment === tab;
    btn.className = isActive
      ? "px-3 py-1 rounded-md bg-primary text-on-primary cursor-pointer"
      : "px-3 py-1 rounded-md text-text-secondary hover:text-text-primary cursor-pointer";
  });
}

function renderServersList(servers) {
  const container = document.getElementById("fleetNodesList");
  if (!servers.length) {
    container.innerHTML = `
      <div class="bg-surface border border-border rounded-xl p-10 text-center">
        <div class="font-display text-[17px] font-semibold text-text-primary mb-1">No matching nodes found</div>
        <p class="text-[13px] text-text-secondary">Adjust your search filters or spin up a new ephemeral sandbox.</p>
      </div>
    `;
    return;
  }

  container.innerHTML = servers.map((srv) => {
    const isRunning = srv.status === "running" || srv.status === "available" || srv.status === "pending";
    const ttlText = srv.active_extension?.extended_until ? `${timeUntil(srv.active_extension.extended_until)} left` : "No TTL set";

    if (!isRunning) {
      return `
        <div class="bg-surface border border-border rounded-xl p-5 flex flex-col lg:flex-row lg:items-center justify-between gap-4">
          <div>
            <div class="flex flex-wrap items-center gap-2">
              <h3 class="font-display font-semibold text-[16px] text-text-primary">${escapeHtml(srv.display_name)}</h3>
              <span class="font-mono-tech text-[10px] font-semibold uppercase px-2 py-0.5 rounded bg-surface-container text-text-secondary">HIBERNATED</span>
              <span class="font-mono-tech text-[11.5px] text-text-muted">AWS ${escapeHtml(srv.instance_class)} · ${escapeHtml(srv.region)} · Stopped ${escapeHtml(srv.idle_ago_text || "recently")}</span>
            </div>
            <div class="text-[12.5px] text-text-secondary mt-1.5">
              Zero-compute cold standby · <span class="text-success font-medium">+$${Number(srv.saved_today || 14.20).toFixed(2)} saved today</span> · ${escapeHtml(srv.schedule_preset)}
            </div>
          </div>
          <div class="flex items-center gap-2">
            <button type="button" data-action="wake-srv" data-srv-id="${escapeHtml(srv.id)}" class="px-4 py-2 bg-primary hover:bg-primary-hover text-on-primary rounded-lg text-[13px] font-medium cursor-pointer">Power On (Wake Up)</button>
            <a href="logs.html?q=${encodeURIComponent(srv.display_name)}" class="px-3 py-2 bg-surface hover:bg-surface-container border border-border rounded-lg text-[13px] font-medium text-text-secondary">Logs</a>
          </div>
        </div>
      `;
    }

    return `
      <div class="bg-surface border border-border rounded-xl p-5 space-y-4">
        <div class="flex flex-col lg:flex-row lg:items-center justify-between gap-4 pb-4 border-b border-border-subtle">
          <div>
            <div class="flex flex-wrap items-center gap-2">
              <h3 class="font-display font-semibold text-[16px] text-text-primary">${escapeHtml(srv.display_name)}</h3>
              <span class="font-mono-tech text-[10px] font-semibold uppercase px-2 py-0.5 rounded bg-success/10 text-success">RUNNING</span>
              <span class="font-mono-tech text-[10px] px-2 py-0.5 rounded bg-background border border-border text-text-secondary">${escapeHtml(srv.environment)}</span>
              <span class="font-mono-tech text-[11.5px] text-text-muted">AWS ${escapeHtml(srv.instance_class)} (${Number(srv.vcpu)} vCPU · ${Number(srv.ram_gb)}GB) · ${escapeHtml(srv.region)}</span>
            </div>
            <div class="flex flex-wrap items-center gap-3 mt-1.5 text-[12.5px] text-text-secondary">
              <code class="font-mono-tech text-[11.5px] bg-background border border-border-subtle px-1.5 py-0.5 rounded text-text-primary">${escapeHtml(srv.branch)}</code>
              <span>${escapeHtml(srv.owner)} (${escapeHtml(srv.squad)})</span>
              <span class="font-mono-tech text-[12px] text-accent">${escapeHtml(srv.internal_url)} ↗</span>
            </div>
          </div>
          <div class="flex flex-wrap items-center gap-2">
            <button type="button" data-action="custom-extend" data-srv-id="${escapeHtml(srv.id)}" data-srv-name="${escapeHtml(srv.display_name)}" data-instance-id="${escapeHtml(srv.instance_id)}" class="bg-background border border-border hover:border-primary rounded-lg px-3 py-1.5 text-right cursor-pointer" title="Set custom IST deadline">
              <div class="font-mono-tech text-[9.5px] uppercase text-text-muted">Auto-Sleep in</div>
              <div class="font-mono-tech text-[12.5px] font-semibold text-text-primary">${escapeHtml(ttlText)}</div>
            </button>
            <button type="button" data-action="extend-hours" data-hours="1" data-srv-id="${escapeHtml(srv.id)}" class="px-2.5 py-1.5 bg-surface hover:bg-surface-container border border-border rounded-lg font-mono-tech text-[12px] font-medium cursor-pointer">+1h</button>
            <button type="button" data-action="extend-hours" data-hours="2" data-srv-id="${escapeHtml(srv.id)}" class="px-2.5 py-1.5 bg-surface hover:bg-surface-container border border-border rounded-lg font-mono-tech text-[12px] font-medium cursor-pointer">+2h Extend</button>
            <button type="button" data-action="open-shell" data-srv-id="${escapeHtml(srv.id)}" data-srv-name="${escapeHtml(srv.display_name)}" class="px-2.5 py-1.5 bg-surface hover:bg-surface-container border border-border rounded-lg text-[12px] font-medium cursor-pointer">Shell</button>
            <button type="button" data-action="reboot-srv" data-srv-id="${escapeHtml(srv.id)}" data-srv-name="${escapeHtml(srv.display_name)}" class="px-2.5 py-1.5 bg-surface hover:bg-surface-container border border-border rounded-lg text-[12px] font-medium cursor-pointer">Reboot</button>
            <button type="button" data-action="sleep-srv" data-srv-id="${escapeHtml(srv.id)}" data-srv-name="${escapeHtml(srv.display_name)}" class="px-2.5 py-1.5 bg-surface hover:bg-surface-container border border-border rounded-lg text-[12px] font-medium text-secondary cursor-pointer">Sleep</button>
          </div>
        </div>
        <div class="grid grid-cols-1 md:grid-cols-4 gap-3 font-mono-tech text-[11.5px]">
          <div class="bg-background border border-border-subtle rounded-lg p-3">
            <div class="flex justify-between text-text-secondary mb-1.5"><span>CPU LOAD</span><span class="text-text-primary font-semibold">${Number(srv.cpu_pct)}%</span></div>
            <div class="w-full bg-border h-1.5 rounded-full"><div class="bg-primary h-full rounded-full" style="width:${Number(srv.cpu_pct)}%"></div></div>
          </div>
          <div class="bg-background border border-border-subtle rounded-lg p-3">
            <div class="flex justify-between text-text-secondary mb-1.5"><span>MEMORY</span><span class="text-text-primary font-semibold">${Number(srv.ram_pct)}% (${Number(srv.ram_used_gb)} GB)</span></div>
            <div class="w-full bg-border h-1.5 rounded-full"><div class="bg-accent h-full rounded-full" style="width:${Number(srv.ram_pct)}%"></div></div>
          </div>
          <div class="bg-background border border-border-subtle rounded-lg p-3 flex flex-col justify-center">
            <div class="text-text-muted text-[10px]">NETWORK I/O</div>
            <div class="text-text-primary font-semibold mt-0.5">${escapeHtml(srv.network_io)}</div>
          </div>
          <div class="bg-background border border-border-subtle rounded-lg p-3 flex flex-col justify-center">
            <div class="text-text-muted text-[10px]">SCHEDULE PRESET</div>
            <div class="text-text-primary font-semibold mt-0.5">${escapeHtml(srv.schedule_preset)}</div>
          </div>
        </div>
      </div>
    `;
  }).join("");
}

// ─── Filters & Bulk Actions ────────────────────────────────────

document.getElementById("envTabBar").addEventListener("click", (e) => {
  const btn = e.target.closest("[data-env-tab]");
  if (!btn) return;
  state.environment = btn.dataset.envTab;
  loadFleet();
});

document.getElementById("fleetSearchInput").addEventListener("input", debounce((e) => {
  state.q = e.target.value;
  loadFleet();
}, 200));

document.getElementById("fleetStatusSelect").addEventListener("change", (e) => {
  state.status = e.target.value;
  loadFleet();
});

document.getElementById("fleetSquadSelect").addEventListener("change", (e) => {
  state.squad = e.target.value;
  loadFleet();
});

document.getElementById("fleetClusterFilter").addEventListener("change", (e) => {
  state.cluster = e.target.value;
  setActiveCluster(state.cluster);
  updateBreadcrumb();
  loadFleet();
});

document.getElementById("fleetExtendAllBtn").addEventListener("click", async () => {
  try {
    const res = await api.post("/api/servers/bulk/extend", {
      hours: 2,
      cluster: state.cluster,
    });
    showToast(res.message || "Extended all active nodes by +2h", "success");
    await loadFleet();
  } catch (err) {
    showToast(err.message, "error");
  }
});

document.getElementById("fleetHibernateAllBtn").addEventListener("click", async () => {
  const ok = await showConfirm({
    title: "Hibernate Non-Prod Nodes",
    message: "This will gracefully stop all running UAT, Dev, and Preview nodes and clear their EXTEND_UNTIL protection tags.",
    confirmText: "Hibernate All",
    type: "danger",
  });
  if (!ok) return;
  try {
    const res = await api.post("/api/servers/bulk/hibernate", { cluster: state.cluster });
    showToast(res.message || "Non-prod fleet hibernated", "success");
    await loadFleet();
  } catch (err) {
    showToast(err.message, "error");
  }
});

// ─── Node Actions Delegation ───────────────────────────────────

document.getElementById("fleetNodesList").addEventListener("click", async (e) => {
  const btn = e.target.closest("[data-action]");
  if (!btn) return;
  const action = btn.dataset.action;
  const srvId = btn.dataset.srvId;

  try {
    if (action === "extend-hours") {
      const hrs = Number(btn.dataset.hours || 2);
      const res = await api.post(`/api/servers/${srvId}/extend`, { hours: hrs, reason: `Fleet +${hrs}h button` });
      showToast(res.message || `Extended by +${hrs}h`, "success");
      await loadFleet();
    } else if (action === "wake-srv") {
      await api.post(`/api/servers/${srvId}/start`, {});
      showToast("Instance woken up (+2h TTL)", "success");
      await loadFleet();
    } else if (action === "reboot-srv") {
      const ok = await showConfirm({
        title: "Reboot Server",
        message: `Gracefully reboot "${btn.dataset.srvName}" now?`,
        confirmText: "Reboot Node",
      });
      if (!ok) return;
      const res = await api.post(`/api/servers/${srvId}/restart`, {});
      showToast(res.message || `${btn.dataset.srvName} reboot initiated`, "success");
      await loadFleet();
    } else if (action === "sleep-srv") {
      const ok = await showConfirm({
        title: "Hibernate Server",
        message: `Put "${btn.dataset.srvName}" into cold standby now?`,
        confirmText: "Sleep Node",
        type: "danger",
      });
      if (!ok) return;
      await api.post(`/api/servers/${srvId}/stop`, {});
      showToast(`${btn.dataset.srvName} hibernated`, "info");
      await loadFleet();
    } else if (action === "open-shell") {
      shellTarget = { id: srvId, name: btn.dataset.srvName };
      document.getElementById("shellTitle").textContent = `SSM Shell · ${shellTarget.name}`;
      document.getElementById("shellOutput").textContent = `Connected to ${shellTarget.name} via Xenon SSM.\nType 'help' or run 'uptime', 'free -m', 'redis-cli info'.\n\n`;
      openModal("shellModal");
      document.getElementById("shellInput").focus();
    } else if (action === "custom-extend") {
      customExtendTarget = { id: srvId, name: btn.dataset.srvName };
      document.getElementById("customExtendTitle").textContent = btn.dataset.srvName;
      document.getElementById("customExtendInstanceId").textContent = btn.dataset.instanceId;
      const now = new Date();
      const ist = new Date(now.toLocaleString("en-US", { timeZone: "Asia/Kolkata" }));
      ist.setHours(21, 0, 0, 0);
      if (ist <= now) ist.setDate(ist.getDate() + 1);
      const yyyy = ist.getFullYear();
      const mm = String(ist.getMonth() + 1).padStart(2, "0");
      const dd = String(ist.getDate()).padStart(2, "0");
      document.getElementById("customExtendDate").value = `${yyyy}-${mm}-${dd}`;
      document.getElementById("customExtendTime").value = "21:00";
      document.getElementById("customExtendReason").value = "";
      updateCustomPreview();
      openModal("customExtendModal");
    }
  } catch (err) {
    showToast(err.message, "error");
  }
});

function updateCustomPreview() {
  const d = document.getElementById("customExtendDate").value;
  const t = document.getElementById("customExtendTime").value;
  const preview = document.getElementById("customExtendPreview");
  if (!d || !t) return;
  const [y, mo, day] = d.split("-").map(Number);
  const [h, m] = t.split(":").map(Number);
  const utc = new Date(Date.UTC(y, mo - 1, day, h - 5, m - 30));
  const diff = utc.getTime() - Date.now();
  if (diff <= 0) {
    preview.textContent = "Selected deadline is in the past — please choose a future time.";
    return;
  }
  const hh = Math.floor(diff / 3600000);
  const mm2 = Math.floor((diff % 3600000) / 60000);
  preview.textContent = `Node stays protected for ${hh}h ${mm2}m (UTC ${utc.toISOString().replace(".000Z", "Z")})`;
}

document.getElementById("customExtendDate").addEventListener("change", updateCustomPreview);
document.getElementById("customExtendTime").addEventListener("change", updateCustomPreview);

document.getElementById("customExtendForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  if (!customExtendTarget) return;
  const d = document.getElementById("customExtendDate").value;
  const t = document.getElementById("customExtendTime").value;
  const [y, mo, day] = d.split("-").map(Number);
  const [h, m] = t.split(":").map(Number);
  const utc = new Date(Date.UTC(y, mo - 1, day, h - 5, m - 30));
  if (utc <= new Date()) {
    showToast("Extension time must be in the future", "error");
    return;
  }
  try {
    await api.post(`/api/servers/${customExtendTarget.id}/extend`, {
      extended_until: utc.toISOString(),
      reason: document.getElementById("customExtendReason").value.trim() || undefined,
    });
    closeModal("customExtendModal");
    showToast(`Extended ${customExtendTarget.name} until ${d} ${t} IST`, "success");
    await loadFleet();
  } catch (err) {
    showToast(err.message, "error");
  }
});

// ─── Spin Up Sandbox & AWS Tag Discover Modal ──────────────────

document.getElementById("openSpinUpBtn").addEventListener("click", () => {
  document.getElementById("spinTabDiscover").classList.toggle("hidden", !isAdmin());
  openModal("spinUpModal");
});

document.getElementById("spinTabCreate").addEventListener("click", () => {
  document.getElementById("spinUpForm").classList.remove("hidden");
  document.getElementById("discoverPanel").classList.add("hidden");
  document.getElementById("spinTabCreate").className = "px-3 py-1 rounded-md bg-primary text-on-primary cursor-pointer";
  document.getElementById("spinTabDiscover").className = "px-3 py-1 rounded-md bg-background border border-border text-text-secondary cursor-pointer";
});

document.getElementById("spinTabDiscover").addEventListener("click", () => {
  document.getElementById("spinUpForm").classList.add("hidden");
  document.getElementById("discoverPanel").classList.remove("hidden");
  document.getElementById("spinTabDiscover").className = "px-3 py-1 rounded-md bg-primary text-on-primary cursor-pointer";
  document.getElementById("spinTabCreate").className = "px-3 py-1 rounded-md bg-background border border-border text-text-secondary cursor-pointer";
});

document.getElementById("spinUpForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    await api.post("/api/servers", {
      display_name: document.getElementById("spinName").value.trim(),
      instance_id: document.getElementById("spinInstanceId").value.trim(),
      type: document.getElementById("spinType").value,
      environment: document.getElementById("spinEnv").value,
      region: document.getElementById("spinRegion").value.trim(),
      instance_class: document.getElementById("spinClass").value.trim(),
      branch: document.getElementById("spinBranch").value.trim(),
    });
    closeModal("spinUpModal");
    showToast("Sandbox registered and powered on (+2h TTL)", "success");
    e.target.reset();
    await loadFleet();
  } catch (err) {
    showToast(err.message, "error");
  }
});

document.getElementById("runDiscoverBtn").addEventListener("click", async () => {
  const reg = document.getElementById("discoverRegionInput").value.trim() || "ap-south-1";
  const list = document.getElementById("discoverList");
  list.textContent = "Scanning AWS EC2 & RDS tags…";
  try {
    const res = await api.get(`/api/servers/discover?region=${encodeURIComponent(reg)}`);
    const instances = res.instances || [];
    if (!instances.length) {
      list.innerHTML = `<div class="p-3 bg-background border border-border rounded-lg text-text-muted">No EC2 or RDS instances found with tag TURN_UP=UAT_EXTEND in ${escapeHtml(reg)}.</div>`;
      return;
    }
    list.innerHTML = instances.map((i) => `
      <div class="p-3 bg-background border border-border rounded-lg flex items-center justify-between gap-2">
        <div>
          <div class="font-display font-semibold text-text-primary">${escapeHtml(i.display_name)} <span class="font-mono-tech text-[10px] px-1.5 py-0.5 rounded bg-surface border border-border">${escapeHtml(i.type)}</span></div>
          <div class="font-mono-tech text-[11px] text-text-muted">${escapeHtml(i.instance_id)} · ${escapeHtml(i.state)}</div>
        </div>
        ${i.already_added
          ? '<span class="font-mono-tech text-[11px] text-text-muted">Already Added</span>'
          : `<button type="button" data-quick-add="${escapeHtml(i.instance_id)}" data-quick-name="${escapeHtml(i.display_name)}" data-quick-type="${escapeHtml(i.type)}" data-quick-reg="${escapeHtml(i.region)}" class="px-3 py-1 bg-primary text-on-primary rounded text-[12px] cursor-pointer">+ Add</button>`}
      </div>
    `).join("");
  } catch (err) {
    list.textContent = err.message;
  }
});

document.getElementById("discoverList").addEventListener("click", async (e) => {
  const btn = e.target.closest("[data-quick-add]");
  if (!btn) return;
  try {
    await api.post("/api/admin/servers", {
      instance_id: btn.dataset.quickAdd,
      display_name: btn.dataset.quickName,
      type: btn.dataset.quickType,
      region: btn.dataset.quickReg,
    });
    showToast(`Added ${btn.dataset.quickName} to Xenon`, "success");
    btn.replaceWith(Object.assign(document.createElement("span"), {
      className: "font-mono-tech text-[11px] text-success",
      textContent: "Added",
    }));
    await loadFleet();
  } catch (err) {
    showToast(err.message, "error");
  }
});

// Shell Command Runner
document.getElementById("shellForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  if (!shellTarget) return;
  const input = document.getElementById("shellInput");
  const out = document.getElementById("shellOutput");
  const cmd = input.value.trim();
  if (!cmd) return;
  input.value = "";
  out.textContent += `$ ${cmd}\n`;
  try {
    const res = await api.post(`/api/servers/${shellTarget.id}/shell`, { command: cmd });
    out.textContent += `${res.output}\n\n`;
  } catch (err) {
    out.textContent += `error: ${err.message}\n\n`;
  }
  out.scrollTop = out.scrollHeight;
});

// Jenkins & RDS Fleet Infra Modal
async function loadFleetInfraModal() {
  const list = document.getElementById("fleetInfraList");
  if (!list) return;
  try {
    const res = await api.get("/api/servers/infra");
    const items = res?.infra || [];
    if (!items.length) {
      list.innerHTML = `<div class="p-3 bg-background border border-border rounded-lg text-[12.5px] text-text-muted">No infra entries configured yet.</div>`;
      return;
    }
    const canControl = hasPermission("servers.control");
    list.innerHTML = items.map((inf) => `
      <div class="p-3.5 bg-background border border-border rounded-lg flex flex-wrap items-center justify-between gap-3 text-[12.5px]">
        <div class="min-w-0">
          <div class="flex items-center gap-2">
            <span class="w-2 h-2 rounded-full ${inf.ready ? "bg-success" : "bg-secondary"} shrink-0"></span>
            <span class="font-semibold text-text-primary">${escapeHtml(inf.display_name)}</span>
            <code class="font-mono-tech text-[11px] text-text-muted">[${escapeHtml(inf.key)}]</code>
          </div>
          <div class="font-mono-tech text-[11px] text-text-secondary mt-0.5">${escapeHtml(String(inf.type || "").toUpperCase())} · ${escapeHtml(inf.raw || "unknown")} · tech: ${escapeHtml(inf.technology || "both")}</div>
        </div>
        <div class="flex items-center gap-2">
          <span class="font-mono-tech text-[10.5px] font-semibold uppercase px-2 py-0.5 rounded ${inf.ready ? "bg-success/10 text-success" : "bg-secondary/10 text-secondary"}">${inf.ready ? "READY" : "STOPPED"}</span>
          ${(!inf.ready && canControl) ? `<button type="button" data-start-fleet-infra="${escapeHtml(inf.key)}" class="px-2.5 py-1 rounded bg-primary hover:bg-primary-hover text-on-primary text-[11.5px] font-medium cursor-pointer">Start Node</button>` : ""}
        </div>
      </div>
    `).join("");
  } catch (err) {
    list.innerHTML = `<div class="p-3 bg-secondary/10 text-secondary rounded-lg text-[12.5px]">${escapeHtml(err.message)}</div>`;
  }
}

document.getElementById("openFleetInfraBtn")?.addEventListener("click", async () => {
  openModal("fleetInfraModal");
  await loadFleetInfraModal();
});

document.getElementById("fleetInfraRefreshBtn")?.addEventListener("click", loadFleetInfraModal);

document.getElementById("fleetInfraList")?.addEventListener("click", async (e) => {
  const btn = e.target.closest("[data-start-fleet-infra]");
  if (!btn) return;
  const key = btn.dataset.startFleetInfra;
  try {
    await api.post(`/api/servers/infra/${encodeURIComponent(key)}/start`, {});
    showToast(`Started infra node '${key}'`, "success");
    await loadFleetInfraModal();
    await loadFleet();
  } catch (err) {
    showToast(err.message, "error");
  }
});

document.querySelectorAll("[data-close-modal='fleetInfraModal']").forEach((btn) => {
  btn.addEventListener("click", () => closeModal("fleetInfraModal"));
});
document.getElementById("fleetInfraModal")?.addEventListener("click", (e) => {
  if (e.target.id === "fleetInfraModal") closeModal("fleetInfraModal");
});

updateBreadcrumb();
loadFleet();
