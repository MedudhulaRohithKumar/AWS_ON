import {
  api,
  closeModal,
  downloadText,
  escapeHtml,
  formatDate,
  isAdmin,
  isOwner,
  openModal,
  setToken,
  showConfirm,
  showToast,
} from "./api.js";
import { initShell } from "./shell.js";

const urlParams = new URLSearchParams(window.location.search);
const state = {
  tab: urlParams.get("tab") || "integrations",
  settings: null,
  servers: [],
  users: [],
  q: "",
  activeIntegId: null,
};

await initShell({
  activePage: "settings",
  onSearch: (q) => {
    state.q = q.trim().toLowerCase();
    renderCurrentTab();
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

async function loadSettings() {
  try {
    const [settings, servers] = await Promise.all([
      api.get("/api/settings"),
      api.get("/api/servers"),
    ]);
    state.settings = settings;
    state.servers = servers || [];
    updateTabChrome();
    await renderCurrentTab();
  } catch (err) {
    showToast(err.message || "Failed to load settings", "error");
  }
}

function updateTabChrome() {
  const s = state.settings || {};
  const healthy = s.healthy_count ?? 8;
  const total = s.total_count ?? 8;
  document.getElementById("settingsHealthLabel").textContent = `${healthy}/${total} INTEGRATIONS HEALTHY`;

  const integTab = document.querySelector("[data-settings-tab='integrations']");
  if (integTab) integTab.textContent = `Integrations & Webhooks (${total})`;

  document.querySelectorAll("[data-settings-tab]").forEach((btn) => {
    const active = btn.dataset.settingsTab === state.tab;
    btn.className = active
      ? "px-3.5 py-2 border-b-2 border-primary text-text-primary cursor-pointer whitespace-nowrap"
      : "px-3.5 py-2 text-text-secondary hover:text-text-primary cursor-pointer whitespace-nowrap";
  });
}

async function renderCurrentTab() {
  const root = document.getElementById("settingsTabContent");
  const s = state.settings || {};
  const prefs = s.preferences || {};

  if (state.tab === "integrations") {
    let items = s.integrations || [];
    if (state.q) {
      items = items.filter((i) =>
        i.name.toLowerCase().includes(state.q) ||
        i.target.toLowerCase().includes(state.q) ||
        i.description.toLowerCase().includes(state.q)
      );
    }
    root.innerHTML = `
      <section class="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
        ${items.map((i) => `
          <div class="bg-surface border border-border rounded-xl p-5 flex flex-col justify-between gap-4">
            <div>
              <div class="flex items-start justify-between mb-2">
                <div>
                  <h3 class="font-display font-semibold text-[15px] text-text-primary">${escapeHtml(i.name)}</h3>
                  <div class="font-mono-tech text-[11px] text-text-muted">${escapeHtml(i.target)}</div>
                </div>
                <input ${i.enabled ? "checked" : ""} data-toggle-integ="${escapeHtml(i.id)}" class="w-4 h-4 accent-primary cursor-pointer" type="checkbox" />
              </div>
              <p class="text-[12.5px] text-text-secondary leading-relaxed">${escapeHtml(i.description)}</p>
            </div>
            <div class="pt-3 border-t border-border-subtle flex items-center justify-between text-[12px]">
              <span class="font-mono-tech ${i.enabled ? "text-success" : "text-text-muted"}">${escapeHtml(i.status_text)}</span>
              <button type="button" data-manage-integ="${escapeHtml(i.id)}" class="font-medium text-text-primary hover:underline cursor-pointer">${escapeHtml(i.action_label || "Manage →")}</button>
            </div>
          </div>
        `).join("")}
      </section>
    `;
    return;
  }

  if (state.tab === "clusters") {
    root.innerHTML = `
      <div class="space-y-6">
        <div class="bg-surface border border-border rounded-xl p-5 space-y-4">
          <div class="flex items-center justify-between">
            <div>
              <h2 class="font-display text-[17px] font-semibold text-text-primary">Hibernation &amp; TTL Guardrails</h2>
              <p class="text-[12.5px] text-text-secondary">Configure default auto-sleep times and extension bounds across AWS/GCP clusters.</p>
            </div>
          </div>
          <div class="grid grid-cols-1 md:grid-cols-3 gap-4">
            <div>
              <label class="block font-mono-tech text-[10.5px] uppercase text-text-muted mb-1">Nightly Auto-Sleep (UTC)</label>
              <input id="prefAutoSleep" value="${escapeHtml(prefs.auto_sleep_utc || "19:00")}" class="w-full bg-background border border-border rounded-lg px-3 py-2 text-[13px] font-mono-tech" />
            </div>
            <div>
              <label class="block font-mono-tech text-[10.5px] uppercase text-text-muted mb-1">Default Wake TTL (Hours)</label>
              <input id="prefDefaultTtl" type="number" min="1" max="24" value="${Number(prefs.default_ttl_hours || 2)}" class="w-full bg-background border border-border rounded-lg px-3 py-2 text-[13px] font-mono-tech" />
            </div>
            <div>
              <label class="block font-mono-tech text-[10.5px] uppercase text-text-muted mb-1">Max Extension Cap (Hours)</label>
              <input id="prefMaxExt" type="number" min="1" max="72" value="${Number(prefs.max_extension_hours || 24)}" class="w-full bg-background border border-border rounded-lg px-3 py-2 text-[13px] font-mono-tech" />
            </div>
          </div>
        </div>

        <div class="bg-surface border border-border rounded-xl p-5 space-y-4">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h2 class="font-display text-[17px] font-semibold text-text-primary">Registered AWS EC2 &amp; RDS Fleet (${state.servers.length})</h2>
              <p class="text-[12.5px] text-text-secondary">Active infrastructure nodes managed by Xenon &amp; CSR EXTEND_UNTIL automation.</p>
            </div>
            <a href="servers.html" class="px-3 py-1.5 bg-background border border-border rounded-lg text-[12.5px] font-medium text-text-primary hover:bg-surface-container">Manage in Fleet →</a>
          </div>
          <div class="overflow-x-auto">
            <table class="w-full text-left text-[13px]">
              <thead class="font-mono-tech text-[11px] uppercase text-text-muted border-b border-border">
                <tr><th class="py-2 pr-3">Name</th><th class="py-2 pr-3">ID</th><th class="py-2 pr-3">Type</th><th class="py-2 pr-3">Region</th><th class="py-2 pr-3">Status</th><th class="py-2 text-right">Action</th></tr>
              </thead>
              <tbody class="divide-y divide-border-subtle">
                ${state.servers.map((srv) => `
                  <tr>
                    <td class="py-2.5 pr-3 font-medium text-text-primary">${escapeHtml(srv.display_name)}</td>
                    <td class="py-2.5 pr-3 font-mono-tech text-[11.5px] text-text-muted">${escapeHtml(srv.instance_id)}</td>
                    <td class="py-2.5 pr-3 font-mono-tech text-[11px]">${escapeHtml(srv.type)}</td>
                    <td class="py-2.5 pr-3 font-mono-tech text-[11.5px] text-text-secondary">${escapeHtml(srv.region)}</td>
                    <td class="py-2.5 pr-3 font-mono-tech text-[11px] uppercase">${escapeHtml(srv.status)}</td>
                    <td class="py-2.5 text-right">
                      ${isAdmin() ? `<button type="button" data-remove-srv="${escapeHtml(srv.id)}" data-srv-name="${escapeHtml(srv.display_name)}" class="text-[12px] text-secondary hover:underline cursor-pointer">Remove</button>` : "—"}
                    </td>
                  </tr>
                `).join("")}
              </tbody>
            </table>
          </div>
        </div>
      </div>
    `;
    return;
  }

  if (state.tab === "ai-rules") {
    root.innerHTML = `
      <div class="bg-surface border border-border rounded-xl p-6 max-w-2xl space-y-4">
        <div>
          <h2 class="font-display text-[17px] font-semibold text-text-primary">Autonomous AI Sentinel Policy</h2>
          <p class="text-[12.5px] text-text-secondary">Control when Sentinel v4.2 can apply automated remedies vs require human approval.</p>
        </div>
        <label class="flex items-center justify-between p-3.5 bg-background border border-border rounded-lg cursor-pointer">
          <div>
            <div class="text-[13.5px] font-medium text-text-primary">Auto-remediate UAT &amp; Dev anomalies</div>
            <div class="text-[12px] text-text-secondary">Allow autonomous Redis/DB pool scaling and pod restarts in non-prod.</div>
          </div>
          <input id="prefAiAutoUat" type="checkbox" ${prefs.ai_auto_remediate_uat ? "checked" : ""} class="w-4 h-4 accent-primary" />
        </label>
        <label class="flex items-center justify-between p-3.5 bg-background border border-border rounded-lg cursor-pointer">
          <div>
            <div class="text-[13.5px] font-medium text-text-primary">Require 1-click approval in Production</div>
            <div class="text-[12px] text-text-secondary">Hold prod config diffs in queue until Staff DevOps approves.</div>
          </div>
          <input id="prefAiProdApproval" type="checkbox" ${prefs.ai_require_prod_approval ? "checked" : ""} class="w-4 h-4 accent-primary" />
        </label>
        <label class="flex items-center justify-between p-3.5 bg-background border border-border rounded-lg cursor-pointer">
          <div>
            <div class="text-[13.5px] font-medium text-text-primary">Dispatch Slack alerts on Critical RCA</div>
            <div class="text-[12px] text-text-secondary">Post trace summary and rollback button to #alerts.</div>
          </div>
          <input id="prefAiSlack" type="checkbox" ${prefs.ai_slack_critical_alerts ? "checked" : ""} class="w-4 h-4 accent-primary" />
        </label>
        <div>
          <label class="block font-mono-tech text-[10.5px] uppercase text-text-muted mb-1">Confidence Threshold (%)</label>
          <input id="prefAiConf" type="number" min="50" max="100" value="${Number(prefs.ai_confidence_threshold || 90)}" class="w-40 bg-background border border-border rounded-lg px-3 py-2 text-[13px] font-mono-tech" />
        </div>
      </div>
    `;
    return;
  }

  if (state.tab === "team") {
    let usersHtml = "";
    let activityHtml = "";
    if (isAdmin()) {
      const [users, activity] = await Promise.all([
        api.get("/api/admin/users"),
        api.get("/api/admin/activity"),
      ]);
      state.users = users || [];
      usersHtml = `
        <div class="bg-surface border border-border rounded-xl p-5 space-y-4">
          <div class="flex items-center justify-between">
            <div>
              <h2 class="font-display text-[17px] font-semibold text-text-primary">Portal Users &amp; Server RBAC (${state.users.length})</h2>
              <p class="text-[12.5px] text-text-secondary">Manage team accounts, roles, and server assignment permissions.</p>
            </div>
            <button type="button" id="openAddUserBtn" class="px-3.5 py-1.5 bg-primary text-on-primary rounded-lg text-[12.5px] font-medium cursor-pointer">+ Add Member</button>
          </div>
          <div class="overflow-x-auto">
            <table class="w-full text-left text-[13px]">
              <thead class="font-mono-tech text-[11px] uppercase text-text-muted border-b border-border">
                <tr><th class="py-2 pr-3">User</th><th class="py-2 pr-3">Email</th><th class="py-2 pr-3">Role</th><th class="py-2 pr-3">Assigned</th><th class="py-2 pr-3">Status</th><th class="py-2 text-right">Actions</th></tr>
              </thead>
              <tbody class="divide-y divide-border-subtle">
                ${state.users.map((u) => `
                  <tr>
                    <td class="py-2.5 pr-3 font-medium text-text-primary">${escapeHtml(u.display_name || u.username)} <span class="font-mono-tech text-[11px] text-text-muted">@${escapeHtml(u.username)}</span></td>
                    <td class="py-2.5 pr-3 text-text-secondary">${escapeHtml(u.email)}</td>
                    <td class="py-2.5 pr-3 font-mono-tech text-[11px] uppercase">${escapeHtml(u.role)}</td>
                    <td class="py-2.5 pr-3 font-mono-tech text-[11.5px] text-text-secondary">${u.role === "owner" || u.role === "admin" ? "All" : `${(u.assigned_servers || []).length} nodes`}</td>
                    <td class="py-2.5 pr-3 font-mono-tech text-[11px] ${u.is_active ? "text-success" : "text-secondary"}">${u.is_active ? "ACTIVE" : "DISABLED"}</td>
                    <td class="py-2.5 text-right space-x-2">
                      ${u.role === "owner" && !isOwner() ? `<span class="font-mono-tech text-[11px] text-text-muted">Owner</span>` : `<button type="button" data-edit-user="${escapeHtml(u.id)}" class="text-[12px] text-text-primary hover:underline cursor-pointer">Edit</button>${u.is_active && u.role !== "owner" ? `<button type="button" data-disable-user="${escapeHtml(u.id)}" data-username="${escapeHtml(u.username)}" class="text-[12px] text-secondary hover:underline cursor-pointer">Disable</button>` : ""}`}
                    </td>
                  </tr>
                `).join("")}
              </tbody>
            </table>
          </div>
        </div>
      `;

      const filteredAct = (activity || []).slice(0, 20);
      activityHtml = `
        <div class="bg-surface border border-border rounded-xl p-5 space-y-3">
          <h2 class="font-display text-[17px] font-semibold text-text-primary">Workspace Audit Trail</h2>
          <div class="overflow-x-auto">
            <table class="w-full text-left text-[12.5px]">
              <thead class="font-mono-tech text-[10.5px] uppercase text-text-muted border-b border-border">
                <tr><th class="py-2 pr-3">Actor</th><th class="py-2 pr-3">Action</th><th class="py-2 pr-3">Details</th><th class="py-2 pr-3">Time</th><th class="py-2">IP</th></tr>
              </thead>
              <tbody class="divide-y divide-border-subtle">
                ${filteredAct.map((a) => `
                  <tr>
                    <td class="py-2 pr-3 font-medium">${escapeHtml(a.username)}</td>
                    <td class="py-2 pr-3 font-mono-tech text-[11px]">${escapeHtml(a.action)}</td>
                    <td class="py-2 pr-3 text-text-secondary">${escapeHtml(a.details)}</td>
                    <td class="py-2 pr-3 font-mono-tech text-[11px] text-text-muted">${escapeHtml(formatDate(a.timestamp))}</td>
                    <td class="py-2 font-mono-tech text-[11px] text-text-muted">${escapeHtml(a.ip_address || "—")}</td>
                  </tr>
                `).join("")}
              </tbody>
            </table>
          </div>
        </div>
      `;
    }

    root.innerHTML = `
      <div class="space-y-6">
        ${usersHtml}
        <div class="bg-surface border border-border rounded-xl p-5 max-w-lg space-y-3">
          <h2 class="font-display text-[17px] font-semibold text-text-primary">Update Your Password</h2>
          <form id="changePwdForm" class="space-y-3">
            <div>
              <label class="block font-mono-tech text-[10.5px] uppercase text-text-muted mb-1">Current Password</label>
              <input id="curPwd" type="password" required class="w-full bg-background border border-border rounded-lg px-3 py-2 text-[13px]" />
            </div>
            <div>
              <label class="block font-mono-tech text-[10.5px] uppercase text-text-muted mb-1">New Password (min 8 chars)</label>
              <input id="newPwd" type="password" minlength="8" required class="w-full bg-background border border-border rounded-lg px-3 py-2 text-[13px]" />
            </div>
            <button type="submit" class="px-4 py-2 rounded-lg bg-primary text-on-primary text-[13px] font-medium cursor-pointer">Update Password</button>
          </form>
        </div>
        ${activityHtml}
      </div>
    `;
    return;
  }

  if (state.tab === "api-keys") {
    const keys = s.api_keys || [];
    root.innerHTML = `
      <div class="bg-surface border border-border rounded-xl p-5 space-y-4">
        <div class="flex items-center justify-between">
          <div>
            <h2 class="font-display text-[17px] font-semibold text-text-primary">API Keys &amp; Service Tokens</h2>
            <p class="text-[12.5px] text-text-secondary">Authenticate CI runners, Terraform providers, and log shippers against Xenon.</p>
          </div>
          <button type="button" id="openCreateKeyBtn" class="px-3.5 py-1.5 bg-primary text-on-primary rounded-lg text-[12.5px] font-medium cursor-pointer">+ Generate Token</button>
        </div>
        <div class="divide-y divide-border-subtle">
          ${keys.length ? keys.map((k) => `
            <div class="py-3 flex flex-wrap items-center justify-between gap-3">
              <div>
                <div class="font-medium text-[14px] text-text-primary">${escapeHtml(k.name)}</div>
                <div class="font-mono-tech text-[11.5px] text-text-muted">${escapeHtml(k.prefix)}••••••••${escapeHtml(k.last4)} · Scope: ${escapeHtml(k.scope)}</div>
              </div>
              <button type="button" data-revoke-key="${escapeHtml(k.id)}" class="px-3 py-1 bg-background border border-border rounded-lg text-[12px] text-secondary hover:bg-surface-container cursor-pointer">Revoke</button>
            </div>
          `).join("") : '<div class="py-6 text-center text-[13px] text-text-muted">No active API tokens.</div>'}
        </div>
      </div>
    `;
    return;
  }

  if (state.tab === "billing") {
    let reportsHtml = "";
    if (isAdmin()) {
      const [reports, board] = await Promise.all([
        api.get("/api/admin/reports/extra-hours"),
        api.get("/api/admin/reports/leaderboard"),
      ]);
      reportsHtml = `
        <div class="grid grid-cols-1 lg:grid-cols-12 gap-5">
          <div class="lg:col-span-7 bg-surface border border-border rounded-xl p-5 space-y-3">
            <div class="flex items-center justify-between">
              <h2 class="font-display text-[17px] font-semibold text-text-primary">After-Hours UAT Extension Ledger</h2>
              <button type="button" id="exportExtraHoursCsvBtn" class="px-3 py-1 bg-background border border-border rounded-lg text-[12px] font-medium cursor-pointer">Export CSV</button>
            </div>
            <div class="overflow-x-auto">
              <table class="w-full text-left text-[12.5px]">
                <thead class="font-mono-tech text-[10.5px] uppercase text-text-muted border-b border-border">
                  <tr><th class="py-2 pr-3">Instance</th><th class="py-2 pr-3">User</th><th class="py-2 pr-3">Status</th><th class="py-2 text-right">Extra Hrs</th></tr>
                </thead>
                <tbody class="divide-y divide-border-subtle">
                  ${(reports || []).slice(0, 12).map((r) => `
                    <tr>
                      <td class="py-2 pr-3 font-medium">${escapeHtml(r.display_name)} <span class="font-mono-tech text-[10.5px] text-text-muted">${escapeHtml(r.instance_id)}</span></td>
                      <td class="py-2 pr-3">${escapeHtml(r.username)}</td>
                      <td class="py-2 pr-3 font-mono-tech text-[11px]">${escapeHtml(r.status)}</td>
                      <td class="py-2 text-right font-mono-tech font-semibold">${Number(r.extra_hours)}h</td>
                    </tr>
                  `).join("")}
                </tbody>
              </table>
            </div>
          </div>
          <div class="lg:col-span-5 bg-surface border border-border rounded-xl p-5 space-y-3">
            <h2 class="font-display text-[17px] font-semibold text-text-primary">Team Usage Leaderboard</h2>
            <div class="divide-y divide-border-subtle">
              ${(board || []).map((u) => `
                <div class="py-2.5 flex items-center justify-between text-[13px]">
                  <div class="flex items-center gap-2.5">
                    <span class="font-mono-tech text-[12px] font-semibold text-text-muted">#${u.rank}</span>
                    <span class="font-medium text-text-primary">${escapeHtml(u.username)}</span>
                  </div>
                  <div class="font-mono-tech text-[12px]">
                    <span class="text-text-secondary mr-3">${u.total_extensions} ext</span>
                    <strong class="text-text-primary">${u.total_extra_hours}h</strong>
                  </div>
                </div>
              `).join("")}
            </div>
          </div>
        </div>
      `;
    }

    root.innerHTML = `
      <div class="space-y-6">
        <div class="bg-surface border border-border rounded-xl p-5 max-w-lg space-y-3">
          <h2 class="font-display text-[17px] font-semibold text-text-primary">Monthly FinOps Savings Target</h2>
          <div>
            <label class="block font-mono-tech text-[10.5px] uppercase text-text-muted mb-1">Monthly Cloud Savings Goal (USD)</label>
            <input id="prefFinopsGoal" type="number" min="100" step="100" value="${Number(prefs.finops_monthly_goal || 2100)}" class="w-48 bg-background border border-border rounded-lg px-3 py-2 text-[13px] font-mono-tech" />
          </div>
        </div>
        ${reportsHtml}
      </div>
    `;
  }
}

// ─── Event Delegation ──────────────────────────────────────────

document.getElementById("settingsTabsBar").addEventListener("click", (e) => {
  const btn = e.target.closest("[data-settings-tab]");
  if (!btn) return;
  state.tab = btn.dataset.settingsTab;
  updateTabChrome();
  renderCurrentTab();
});

document.getElementById("syncAllBtn").addEventListener("click", async () => {
  try {
    const res = await api.post("/api/settings/integrations/sync-all", {});
    showToast(res.message || "All integrations synced", "success");
    await loadSettings();
  } catch (err) {
    showToast(err.message, "error");
  }
});

document.getElementById("savePreferencesBtn").addEventListener("click", async () => {
  const payload = {};
  const val = (id) => document.getElementById(id)?.value;
  const chk = (id) => document.getElementById(id)?.checked;

  if (document.getElementById("prefAutoSleep")) payload.auto_sleep_utc = val("prefAutoSleep");
  if (document.getElementById("prefDefaultTtl")) payload.default_ttl_hours = Number(val("prefDefaultTtl"));
  if (document.getElementById("prefMaxExt")) payload.max_extension_hours = Number(val("prefMaxExt"));
  if (document.getElementById("prefFinopsGoal")) payload.finops_monthly_goal = Number(val("prefFinopsGoal"));
  if (document.getElementById("prefAiAutoUat")) payload.ai_auto_remediate_uat = chk("prefAiAutoUat");
  if (document.getElementById("prefAiProdApproval")) payload.ai_require_prod_approval = chk("prefAiProdApproval");
  if (document.getElementById("prefAiSlack")) payload.ai_slack_critical_alerts = chk("prefAiSlack");
  if (document.getElementById("prefAiConf")) payload.ai_confidence_threshold = Number(val("prefAiConf"));

  try {
    await api.put("/api/settings/preferences", payload);
    showToast("Workspace preferences saved", "success");
    await loadSettings();
  } catch (err) {
    showToast(err.message, "error");
  }
});

const contentEl = document.getElementById("settingsTabContent");

contentEl.addEventListener("change", async (e) => {
  const chk = e.target.closest("[data-toggle-integ]");
  if (!chk) return;
  try {
    await api.put(`/api/settings/integrations/${chk.dataset.toggleInteg}`, {
      enabled: chk.checked,
    });
    showToast("Integration status updated", "success");
    await loadSettings();
  } catch (err) {
    showToast(err.message, "error");
  }
});

contentEl.addEventListener("click", async (e) => {
  const manageBtn = e.target.closest("[data-manage-integ]");
  if (manageBtn) {
    const integ = (state.settings?.integrations || []).find((i) => i.id === manageBtn.dataset.manageInteg);
    if (!integ) return;
    state.activeIntegId = integ.id;
    document.getElementById("integModalTitle").textContent = integ.name;
    const cfgRows = Object.entries(integ.config || {}).map(([k, v]) => `
      <div class="grid grid-cols-3 gap-2 items-center py-1.5 border-b border-border-subtle last:border-b-0">
        <label class="font-mono-tech text-[11.5px] text-text-muted truncate">${escapeHtml(k)}</label>
        <input data-integ-cfg-key="${escapeHtml(k)}" value="${escapeHtml(String(v))}" class="col-span-2 bg-surface border border-border rounded px-2.5 py-1 text-[12px] font-mono-tech text-text-primary focus:outline-none focus:border-primary" />
      </div>
    `).join("");
    document.getElementById("integModalBody").innerHTML = `
      <p>${escapeHtml(integ.description)}</p>
      <div class="bg-background border border-border rounded-lg p-3 space-y-1">${cfgRows || '<div class="text-[12px] text-text-muted">No custom parameters configured.</div>'}</div>
    `;
    openModal("integModal");
    return;
  }

  if (e.target.id === "openAddUserBtn") {
    document.getElementById("editUserId").value = "";
    document.getElementById("userModalTitle").textContent = "Add Team Member";
    document.getElementById("userForm").reset();
    document.getElementById("usrUsername").disabled = false;
    document.getElementById("usrPassword").required = true;
    populateUserServers([]);
    openModal("userModal");
    return;
  }

  const editBtn = e.target.closest("[data-edit-user]");
  if (editBtn) {
    const u = state.users.find((x) => x.id === editBtn.dataset.editUser);
    if (!u) return;
    document.getElementById("editUserId").value = u.id;
    document.getElementById("userModalTitle").textContent = `Edit @${u.username}`;
    document.getElementById("usrUsername").value = u.username;
    document.getElementById("usrUsername").disabled = true;
    document.getElementById("usrDisplayName").value = u.display_name || "";
    document.getElementById("usrEmail").value = u.email;
    document.getElementById("usrRole").value = u.role;
    document.getElementById("usrPassword").value = "";
    document.getElementById("usrPassword").required = false;
    populateUserServers(u.assigned_servers || []);
    openModal("userModal");
    return;
  }

  const disableBtn = e.target.closest("[data-disable-user]");
  if (disableBtn) {
    const ok = await showConfirm({
      title: "Deactivate Account",
      message: `Deactivate user '@${disableBtn.dataset.username}'?`,
      confirmText: "Deactivate",
      type: "danger",
    });
    if (!ok) return;
    try {
      await api.delete(`/api/admin/users/${disableBtn.dataset.disableUser}`);
      showToast("User deactivated", "info");
      await renderCurrentTab();
    } catch (err) {
      showToast(err.message, "error");
    }
    return;
  }

  const rmSrv = e.target.closest("[data-remove-srv]");
  if (rmSrv) {
    const ok = await showConfirm({
      title: "Remove Server from Registry",
      message: `Remove '${rmSrv.dataset.srvName}' from Xenon? (AWS instance will not be terminated.)`,
      confirmText: "Remove",
      type: "danger",
    });
    if (!ok) return;
    try {
      await api.delete(`/api/admin/servers/${rmSrv.dataset.removeSrv}`);
      showToast("Server removed from registry", "info");
      await loadSettings();
    } catch (err) {
      showToast(err.message, "error");
    }
    return;
  }

  if (e.target.id === "openCreateKeyBtn") {
    document.getElementById("createdKeyReveal").classList.add("hidden");
    document.getElementById("apiKeyForm").reset();
    openModal("apiKeyModal");
    return;
  }

  const revokeBtn = e.target.closest("[data-revoke-key]");
  if (revokeBtn) {
    try {
      await api.delete(`/api/settings/api-keys/${revokeBtn.dataset.revokeKey}`);
      showToast("API token revoked", "info");
      await loadSettings();
    } catch (err) {
      showToast(err.message, "error");
    }
    return;
  }

  if (e.target.id === "exportExtraHoursCsvBtn") {
    try {
      const csv = await api.get("/api/admin/reports/export");
      downloadText("xenon-extra-hours-report.csv", csv, "text/csv");
      showToast("Exported extra-hours CSV report", "success");
    } catch (err) {
      showToast(err.message, "error");
    }
  }
});

contentEl.addEventListener("submit", async (e) => {
  if (e.target.id !== "changePwdForm") return;
  e.preventDefault();
  try {
    const res = await api.put("/api/auth/password", {
      current_password: document.getElementById("curPwd").value,
      new_password: document.getElementById("newPwd").value,
    });
    if (res?.access_token) {
      setToken(res.access_token);
    }
    showToast("Password updated cleanly — session refreshed", "success");
    e.target.reset();
  } catch (err) {
    showToast(err.message, "error");
  }
});

document.getElementById("integTestBtn").addEventListener("click", async () => {
  if (!state.activeIntegId) return;
  try {
    const res = await api.post(`/api/settings/integrations/${state.activeIntegId}/test`, {});
    showToast(res.message || "Webhook test succeeded", "success");
  } catch (err) {
    showToast(err.message, "error");
  }
});

document.getElementById("integSaveBtn")?.addEventListener("click", async () => {
  if (!state.activeIntegId) return;
  const config = {};
  document.querySelectorAll("#integModalBody [data-integ-cfg-key]").forEach((inp) => {
    config[inp.dataset.integCfgKey] = inp.value.trim();
  });
  try {
    await api.put(`/api/settings/integrations/${state.activeIntegId}`, { config });
    closeModal("integModal");
    showToast("Integration configuration saved", "success");
    await loadSettings();
  } catch (err) {
    showToast(err.message, "error");
  }
});

function populateUserServers(selected) {
  const box = document.getElementById("usrServersBox");
  const set = new Set(selected);
  box.innerHTML = state.servers.map((srv) => `
    <label class="flex items-center gap-2 cursor-pointer">
      <input type="checkbox" name="usr_srv" value="${escapeHtml(srv.instance_id)}" ${set.has(srv.instance_id) ? "checked" : ""} class="accent-primary" />
      <span>${escapeHtml(srv.display_name)}</span>
      <span class="font-mono-tech text-[11px] text-text-muted">(${escapeHtml(srv.instance_id)})</span>
    </label>
  `).join("");
}

document.getElementById("userForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const editId = document.getElementById("editUserId").value;
  const assigned = Array.from(document.querySelectorAll("#usrServersBox input[name='usr_srv']:checked")).map((c) => c.value);
  const pwd = document.getElementById("usrPassword").value;

  try {
    if (editId) {
      const payload = {
        display_name: document.getElementById("usrDisplayName").value.trim() || undefined,
        email: document.getElementById("usrEmail").value.trim(),
        role: document.getElementById("usrRole").value,
        assigned_servers: assigned,
      };
      if (pwd) payload.password = pwd;
      await api.put(`/api/admin/users/${editId}`, payload);
      showToast("User updated", "success");
    } else {
      await api.post("/api/admin/users", {
        username: document.getElementById("usrUsername").value.trim(),
        display_name: document.getElementById("usrDisplayName").value.trim() || undefined,
        email: document.getElementById("usrEmail").value.trim(),
        role: document.getElementById("usrRole").value,
        password: pwd,
        assigned_servers: assigned,
      });
      showToast("User created", "success");
    }
    closeModal("userModal");
    await renderCurrentTab();
  } catch (err) {
    showToast(err.message, "error");
  }
});

document.getElementById("apiKeyForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    const res = await api.post("/api/settings/api-keys", {
      name: document.getElementById("keyNameInput").value.trim(),
      scope: document.getElementById("keyScopeInput").value.trim(),
    });
    document.getElementById("createdKeyValue").textContent = res.token;
    document.getElementById("createdKeyReveal").classList.remove("hidden");
    showToast("API token created", "success");
    await loadSettings();
  } catch (err) {
    showToast(err.message, "error");
  }
});

loadSettings();
