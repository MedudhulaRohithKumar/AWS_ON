import {
  api,
  closeModal,
  downloadText,
  escapeHtml,
  formatDate,
  openModal,
  requireOwner,
  showConfirm,
  showToast,
} from "./api.js";
import { initShell } from "./shell.js";

if (requireOwner()) {
await initShell({ activePage: "owner" });

const state = {
  tab: "users",
  overview: null,
  users: [],
  catalog: [],
  roleDefaults: {},
  jobs: [],
  servers: [],
  architecture: null,
  costSummary: null,
  auditEvents: [],
  auditSearch: "",
  auditAction: "ALL",
  costInputs: { users: 25, deploys: 450, logGb: 1.5, useCe: true },
};

document.querySelectorAll("[data-close-modal]").forEach((btn) => {
  btn.addEventListener("click", () => closeModal(btn.dataset.closeModal));
});
document.querySelectorAll(".op-modal-overlay").forEach((ov) => {
  ov.addEventListener("click", (e) => { if (e.target === ov) ov.classList.remove("active"); });
});

async function loadAllOwnerData() {
  try {
    const [overview, users, permCat, jobsResp, servers, arch, costSum, auditResp, mailResp] = await Promise.all([
      api.get("/api/owner/overview"),
      api.get("/api/owner/users"),
      api.get("/api/owner/permissions-catalog"),
      api.get("/api/pipelines/jenkins/jobs"),
      api.get("/api/servers"),
      api.get("/api/metrics/architecture"),
      api.get(`/api/metrics/cost-summary?users=${state.costInputs.users}&deploys_per_month=${state.costInputs.deploys}&log_gb=${state.costInputs.logGb}&use_cost_explorer=${state.costInputs.useCe}`),
      api.get("/api/owner/audit?limit=150"),
      api.get("/api/owner/mail-config"),
    ]);

    state.overview = overview;
    state.users = users || [];
    state.catalog = permCat?.catalog || [];
    state.roleDefaults = permCat?.role_defaults || {};
    state.jobs = jobsResp?.jobs || [];
    state.servers = servers || [];
    state.architecture = arch;
    state.costSummary = costSum;
    state.auditEvents = auditResp?.events || [];
    state.mailConfig = mailResp?.config || {};
    state.mailLogs = mailResp?.recent_logs || [];

    renderKpis();
    renderCurrentTab();
  } catch (err) {
    showToast(err.message || "Failed to load Owner Portal", "error");
  }
}

function renderKpis() {
  const ov = state.overview || {};
  const ddb = ov.dynamodb || {};
  const cost = state.costSummary || {};
  const fleet = cost.fleet || {};

  document.getElementById("ownUsersCount").textContent = String(ov.total_users ?? state.users.length);
  const rc = ov.role_counts || {};
  document.getElementById("ownRolesMeta").textContent = `${rc.owner || 0} owner · ${rc.admin || 0} admin · ${rc.user || 0} dev`;
  document.getElementById("ownSessionsMeta").textContent = `${ov.active_sessions ?? 0} live session claim(s)`;

  document.getElementById("ownDdbUsed").textContent = `${Number(ddb.used_mb ?? 0).toFixed(3)} MB`;
  document.getElementById("ownDdbItems").textContent = `${ddb.item_count ?? 0} items · ${ddb.provisioned_rcu || 25} RCU/${ddb.provisioned_wcu || 25} WCU · $0.00/mo`;

  document.getElementById("ownInbuiltUsd").textContent = `$${Number(cost.xenon_hosting_monthly_usd ?? 0).toFixed(2)}`;
  document.getElementById("ownRoiBadge").textContent = `${cost.roi_multiple ?? 0}x FinOps ROI across 8 Lambdas`;

  document.getElementById("ownFleetSavings").textContent = `$${Math.round(fleet.monthly_savings_usd || 0).toLocaleString()}`;
  document.getElementById("ownFleetSpend").textContent = `Actual fleet burn: $${Math.round(fleet.monthly_actual_spend_usd || 0).toLocaleString()}/mo`;
}

function updateTabButtons() {
  document.querySelectorAll("[data-owner-tab]").forEach((btn) => {
    const active = btn.dataset.ownerTab === state.tab;
    btn.className = active
      ? "px-4 py-2 border-b-2 border-primary text-text-primary cursor-pointer"
      : "px-4 py-2 text-text-secondary hover:text-text-primary cursor-pointer";
  });
}

function renderCurrentTab() {
  updateTabButtons();
  const root = document.getElementById("ownerTabRoot");

  if (state.tab === "users") {
    root.innerHTML = `
      <div class="bg-surface border border-border rounded-xl overflow-hidden">
        <div class="px-5 py-4 border-b border-border flex flex-wrap items-center justify-between gap-3">
          <div>
            <h2 class="font-display text-[17px] font-semibold text-text-primary">Users, Permissions &amp; Session Governance</h2>
            <p class="text-[12.5px] text-text-secondary">Edit permissions, rename usernames in-place, assign pipelines/servers, or revoke live sessions immediately.</p>
          </div>
          <span class="font-mono-tech text-[11px] px-2.5 py-1 rounded bg-background border border-border text-text-secondary">${state.users.length} accounts</span>
        </div>
        <div class="overflow-x-auto">
          <table class="w-full text-left text-[13px]">
            <thead class="bg-background border-b border-border font-mono-tech text-[10.5px] uppercase text-text-muted">
              <tr>
                <th class="px-5 py-3">User</th>
                <th class="px-4 py-3">Role &amp; Tech</th>
                <th class="px-4 py-3">Access Scope</th>
                <th class="px-4 py-3">Live Session</th>
                <th class="px-5 py-3 text-right">Owner Actions</th>
              </tr>
            </thead>
            <tbody class="divide-y divide-border-subtle">
              ${state.users.map((u) => {
                const roleColor = u.role === "owner" ? "bg-secondary text-on-primary" : u.role === "admin" ? "bg-primary text-on-primary" : "bg-background border border-border text-text-secondary";
                const permCount = Object.values(u.permissions || {}).filter(Boolean).length;
                const jobsTxt = (u.allowed_jobs || []).includes("*") ? "All pipelines (*)" : `${(u.allowed_jobs || []).length} pipeline(s)`;
                const srvTxt = u.role in { owner: 1, admin: 1 } ? "All nodes" : `${(u.assigned_servers || []).length} node(s)`;
                return `
                  <tr class="${u.is_active ? "" : "opacity-60"} hover:bg-background/60">
                    <td class="px-5 py-3.5">
                      <div class="font-semibold text-text-primary">${escapeHtml(u.display_name || u.username)} <code class="font-mono-tech text-[11.5px] text-text-secondary">@${escapeHtml(u.username)}</code></div>
                      <div class="font-mono-tech text-[11px] text-text-muted">${escapeHtml((u.emails || [u.email]).join(", "))}</div>
                    </td>
                    <td class="px-4 py-3.5">
                      <div class="flex items-center gap-1.5">
                        <span class="font-mono-tech text-[10px] font-semibold uppercase px-2 py-0.5 rounded ${roleColor}">${escapeHtml(u.role)}</span>
                        <span class="font-mono-tech text-[10px] px-1.5 py-0.5 rounded bg-background border border-border text-text-secondary uppercase">${escapeHtml(u.technology || "ALL")}</span>
                        ${u.is_active ? "" : '<span class="font-mono-tech text-[10px] text-secondary font-semibold">DISABLED</span>'}
                      </div>
                    </td>
                    <td class="px-4 py-3.5 font-mono-tech text-[11.5px] text-text-secondary">
                      <div>${escapeHtml(jobsTxt)} · ${escapeHtml(srvTxt)}</div>
                      <div class="text-text-muted">${permCount}/${state.catalog.length || 16} permissions enabled</div>
                    </td>
                    <td class="px-4 py-3.5 font-mono-tech text-[11px]">
                      ${u.active_session
                        ? `<span class="text-success font-semibold">● ACTIVE</span> <span class="text-text-muted">${escapeHtml(u.active_session.ip || "local")}</span>`
                        : `<span class="text-text-muted">○ Idle</span>`}
                    </td>
                    <td class="px-5 py-3.5 text-right">
                      <div class="inline-flex items-center gap-1.5">
                        <button type="button" data-usr-edit="${escapeHtml(u.id)}" class="px-2.5 py-1 bg-background hover:bg-surface-container border border-border rounded text-[12px] font-medium cursor-pointer">Edit / Rename</button>
                        <button type="button" data-usr-revoke="${escapeHtml(u.id)}" class="px-2.5 py-1 bg-background hover:bg-surface-container border border-border rounded text-[12px] text-text-secondary cursor-pointer">Revoke</button>
                        <button type="button" data-usr-delete="${escapeHtml(u.id)}" class="px-2.5 py-1 bg-background hover:bg-secondary/10 border border-border rounded text-[12px] text-secondary cursor-pointer">Delete</button>
                      </div>
                    </td>
                  </tr>
                `;
              }).join("")}
            </tbody>
          </table>
        </div>
      </div>
    `;
    return;
  }

  if (state.tab === "dynamodb") {
    const ddb = state.overview?.dynamodb || {};
    const fns = state.architecture?.functions || [];
    const pct = Math.max(0.01, Number(ddb.free_tier_pct || 0));
    root.innerHTML = `
      <div class="space-y-6">
        <div class="bg-surface border border-border rounded-xl p-6 space-y-4">
          <div class="flex flex-wrap items-center justify-between gap-4">
            <div>
              <div class="font-mono-tech text-[10.5px] uppercase text-text-muted">SINGLE-TABLE DYNAMODB GUARD</div>
              <h2 class="font-display text-[18px] font-semibold text-text-primary">AWS DynamoDB 25 GB Always Free Tier Monitor</h2>
            </div>
            <span class="font-mono-tech text-[11px] font-semibold px-3 py-1 rounded-full bg-success/10 text-success">
              ${escapeHtml(ddb.backend_mode || "local_dynamodb_emulator")} · $0.00 / mo
            </span>
          </div>
          <div>
            <div class="flex justify-between font-mono-tech text-[12px] mb-1.5">
              <span>Used: <strong>${Number(ddb.used_mb || 0).toFixed(4)} MB</strong> (${pct.toFixed(5)}%)</span>
              <span>Headroom: <strong>${Number(ddb.headroom_gb || 25).toFixed(4)} GB</strong> remaining of 25.0 GB</span>
            </div>
            <div class="w-full bg-surface-container h-2.5 rounded-full overflow-hidden">
              <div class="bg-success h-full rounded-full" style="width:${Math.max(2, Math.min(100, pct))}%"></div>
            </div>
          </div>
          <div class="grid grid-cols-2 md:grid-cols-4 gap-3 text-[12px] font-mono-tech">
            <div class="p-3 bg-background border border-border rounded-lg">RCU: <strong>${ddb.provisioned_rcu || 25}</strong> / 25 Free</div>
            <div class="p-3 bg-background border border-border rounded-lg">WCU: <strong>${ddb.provisioned_wcu || 25}</strong> / 25 Free</div>
            <div class="p-3 bg-background border border-border rounded-lg">TTL Expiry: <strong class="text-success">${ddb.log_retention_days || 7}d IST</strong></div>
            <div class="p-3 bg-background border border-border rounded-lg">Build Logs Cap: <strong>${ddb.max_build_logs_per_pipeline || 5} / pipeline</strong></div>
          </div>
          <div class="grid grid-cols-2 sm:grid-cols-4 gap-2 pt-2">
            ${(ddb.entity_breakdown || []).map((e) => `
              <div class="px-3 py-2 bg-background border border-border-subtle rounded-lg flex justify-between font-mono-tech text-[11px]">
                <span class="text-text-secondary">${escapeHtml(e.entity)}</span>
                <span class="text-text-primary font-semibold">${e.items} (${e.kb} KB)</span>
              </div>
            `).join("")}
          </div>
        </div>

        <div class="bg-surface border border-border rounded-xl p-6">
          <div class="mb-4">
            <div class="font-mono-tech text-[10.5px] uppercase text-text-muted">AWS SAM SERVERLESS MESH</div>
            <h2 class="font-display text-[18px] font-semibold text-text-primary">8 Dedicated AWS Lambda Microservices</h2>
          </div>
          <div class="grid grid-cols-1 md:grid-cols-2 gap-3">
            ${fns.map((fn) => `
              <div class="p-4 bg-background border border-border rounded-xl space-y-1.5">
                <div class="flex items-center justify-between">
                  <span class="font-mono-tech text-[13px] font-semibold text-text-primary">${escapeHtml(fn.function)}</span>
                  <span class="font-mono-tech text-[10px] px-2 py-0.5 rounded bg-surface border border-border text-text-secondary">${fn.memory_mb}MB · ${fn.timeout_s}s</span>
                </div>
                <div class="font-mono-tech text-[11px] text-accent">${escapeHtml(fn.handler)}</div>
                <div class="text-[12px] text-text-secondary">Routes: <code class="font-mono-tech text-[11px]">${escapeHtml((fn.routes || []).join(", "))}</code></div>
                <div class="text-[11px] text-text-muted">Trigger: ${escapeHtml(fn.trigger)}</div>
              </div>
            `).join("")}
          </div>
        </div>
      </div>
    `;
    return;
  }

  if (state.tab === "cost") {
    const cs = state.costSummary || {};
    const ce = cs.cost_explorer || {};
    const fleet = cs.fleet || {};
    root.innerHTML = `
      <div class="grid grid-cols-1 lg:grid-cols-12 gap-6">
        <div class="lg:col-span-7 bg-surface border border-border rounded-xl p-6 space-y-4">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div>
              <div class="font-mono-tech text-[10.5px] uppercase text-text-muted">INBUILT XENON COST BREAKDOWN</div>
              <h2 id="ownCostTabHeadline" class="font-display text-[18px] font-semibold text-text-primary">Control Plane AWS Hosting Bill: $${Number(cs.xenon_hosting_monthly_usd || 0).toFixed(2)}/mo</h2>
            </div>
            <button type="button" id="ownRefreshCeBtn" class="px-3 py-1.5 bg-background hover:bg-surface-container border border-border rounded-lg text-[12px] font-medium cursor-pointer">Refresh CE Cache</button>
          </div>

          <div class="p-4 bg-background border border-border rounded-xl space-y-3">
            <div class="grid grid-cols-1 sm:grid-cols-3 gap-3 text-[12px]">
              <div>
                <div class="flex justify-between mb-1"><span class="text-text-secondary">Engineers</span><strong id="ownCostUsersVal" class="font-mono-tech">${state.costInputs.users}</strong></div>
                <input id="ownCostUsersSlider" type="range" min="5" max="250" step="5" value="${state.costInputs.users}" class="w-full accent-primary cursor-pointer" />
              </div>
              <div>
                <div class="flex justify-between mb-1"><span class="text-text-secondary">Deploys / mo</span><strong id="ownCostDeploysVal" class="font-mono-tech">${state.costInputs.deploys}</strong></div>
                <input id="ownCostDeploysSlider" type="range" min="50" max="3000" step="50" value="${state.costInputs.deploys}" class="w-full accent-primary cursor-pointer" />
              </div>
              <div>
                <div class="flex justify-between mb-1"><span class="text-text-secondary">CW Logs (GB)</span><strong id="ownCostLogVal" class="font-mono-tech">${state.costInputs.logGb}</strong></div>
                <input id="ownCostLogSlider" type="range" min="0.5" max="25" step="0.5" value="${state.costInputs.logGb}" class="w-full accent-primary cursor-pointer" />
              </div>
            </div>
            <label class="flex items-center justify-between pt-2 border-t border-border-subtle text-[12px] cursor-pointer">
              <span class="font-medium text-text-primary">Include AWS Cost Explorer API (6h DynamoDB Cached · $1.20/mo)</span>
              <input id="ownCostCeToggle" type="checkbox" ${state.costInputs.useCe ? "checked" : ""} class="w-4 h-4 accent-primary" />
            </label>
          </div>

          <div id="ownCostItemsList" class="space-y-2">
            ${(cs.items || []).map((it) => `
              <div class="p-3 bg-background border border-border rounded-lg flex items-center justify-between">
                <div>
                  <div class="text-[13px] font-semibold text-text-primary">${escapeHtml(it.service)}</div>
                  <div class="font-mono-tech text-[11px] text-text-muted">${escapeHtml(it.usage)} · <span>${escapeHtml(it.free_tier)}</span></div>
                </div>
                <div class="font-mono-tech text-[14px] font-semibold ${Number(it.monthly_usd) === 0 ? "text-success" : "text-text-primary"}">$${Number(it.monthly_usd).toFixed(2)}</div>
              </div>
            `).join("")}
          </div>
        </div>

        <div class="lg:col-span-5 bg-surface border border-border rounded-xl p-6 space-y-4">
          <div>
            <div class="font-mono-tech text-[10.5px] uppercase text-text-muted">AWS COST EXPLORER MTD (${escapeHtml(ce.source || "rate_engine")})</div>
            <h2 class="font-display text-[18px] font-semibold text-text-primary">Dynamic Fleet Spend: $${Number(ce.mtd_total_usd || 0).toLocaleString()} MTD</h2>
          </div>
          <div class="space-y-2">
            ${(ce.by_service || []).map((s) => `
              <div class="flex items-center justify-between py-2 border-b border-border-subtle text-[12.5px]">
                <span class="text-text-primary font-medium">${escapeHtml(s.service)}</span>
                <span class="font-mono-tech font-semibold text-text-primary">$${Number(s.amount_usd).toFixed(2)}</span>
              </div>
            `).join("")}
          </div>
          <div class="p-3.5 bg-background border border-border rounded-lg font-mono-tech text-[12px] space-y-1">
            <div class="flex justify-between"><span>24×7 Unoptimized Fleet:</span><span>$${Number(fleet.monthly_unoptimized_usd || 0).toLocaleString()}/mo</span></div>
            <div class="flex justify-between"><span>With Auto-Sleep Schedules:</span><span>$${Number(fleet.monthly_actual_spend_usd || 0).toLocaleString()}/mo</span></div>
            <div class="flex justify-between text-success font-semibold pt-1 border-t border-border-subtle"><span>Net Monthly Savings:</span><span id="ownCostNetBenefit">$${Number(cs.net_monthly_benefit_usd || 0).toLocaleString()}/mo</span></div>
          </div>
        </div>
      </div>
    `;
    return;
  }

  if (state.tab === "mail") {
    const mc = state.mailConfig || {};
    const te = mc.team_emails || {};
    const ev = mc.events || {};
    const teamFields = [
      ["dev", "Dev Team"],
      ["qa", "QA Team"],
      ["db", "DB Team"],
      ["devops", "DevOps Team"],
      ["ai", "AI Team"],
      ["cybersec", "Cyber Security"],
    ];
    const eventFlags = [
      ["mr_created", "MR Raised"],
      ["mr_approved", "MR Approved"],
      ["mr_rejected", "MR Rejected"],
      ["pipeline_started", "CodePipeline / Build Started"],
      ["build_completed", "Build Result (Success/Fail)"],
      ["ticket_created", "Workflow Ticket Created"],
      ["db_change_requested", "DB Gate Requested"],
      ["db_change_completed", "DB Gate Completed"],
    ];

    root.innerHTML = `
      <div class="grid grid-cols-1 lg:grid-cols-12 gap-5">
        <form id="ownMailForm" class="lg:col-span-7 bg-surface border border-border rounded-xl p-6 space-y-4">
          <div class="flex items-center justify-between">
            <div>
              <div class="font-mono-tech text-[10.5px] uppercase text-secondary font-semibold">SUPER ADMIN / OWNER EXCLUSIVE</div>
              <h2 class="font-display text-[19px] font-semibold">Portal Mail Configuration</h2>
              <p class="text-[12.5px] text-text-secondary">Controls all CodeCommit MR, DB-gate, and build notification emails across Xenon.</p>
            </div>
            <label class="flex items-center gap-2 text-[12.5px] font-medium cursor-pointer">
              <input id="mcEnabled" type="checkbox" ${mc.enabled !== false ? "checked" : ""} class="w-4 h-4 accent-primary" />
              <span>Enabled</span>
            </label>
          </div>

          <div class="grid grid-cols-1 sm:grid-cols-3 gap-3">
            <div>
              <label class="block font-mono-tech text-[10px] uppercase text-text-muted mb-1">Provider</label>
              <select id="mcProvider" class="w-full bg-background border border-border rounded-lg px-3 py-2 text-[13px]">
                <option value="ses" ${mc.provider === "ses" ? "selected" : ""}>AWS SES</option>
                <option value="smtp" ${mc.provider === "smtp" ? "selected" : ""}>Custom SMTP</option>
                <option value="log_only" ${mc.provider === "log_only" ? "selected" : ""}>Log Only (Local)</option>
              </select>
            </div>
            <div>
              <label class="block font-mono-tech text-[10px] uppercase text-text-muted mb-1">Sender Email</label>
              <input id="mcSender" value="${escapeHtml(mc.sender_email || "noreply@xenon.io")}" class="w-full bg-background border border-border rounded-lg px-3 py-2 text-[13px] font-mono-tech" />
            </div>
            <div>
              <label class="block font-mono-tech text-[10px] uppercase text-text-muted mb-1">Reply-To</label>
              <input id="mcReplyTo" value="${escapeHtml(mc.reply_to || "")}" class="w-full bg-background border border-border rounded-lg px-3 py-2 text-[13px] font-mono-tech" />
            </div>
          </div>

          <div class="grid grid-cols-2 sm:grid-cols-4 gap-3 pt-2 border-t border-border-subtle">
            <div class="col-span-2">
              <label class="block font-mono-tech text-[10px] uppercase text-text-muted mb-1">SMTP Host (if SMTP)</label>
              <input id="mcSmtpHost" value="${escapeHtml(mc.smtp_host || "")}" placeholder="smtp.gmail.com" class="w-full bg-background border border-border rounded-lg px-3 py-2 text-[12.5px] font-mono-tech" />
            </div>
            <div>
              <label class="block font-mono-tech text-[10px] uppercase text-text-muted mb-1">Port</label>
              <input id="mcSmtpPort" type="number" value="${Number(mc.smtp_port || 587)}" class="w-full bg-background border border-border rounded-lg px-3 py-2 text-[12.5px] font-mono-tech" />
            </div>
            <div>
              <label class="block font-mono-tech text-[10px] uppercase text-text-muted mb-1">SMTP User</label>
              <input id="mcSmtpUser" value="${escapeHtml(mc.smtp_user || "")}" class="w-full bg-background border border-border rounded-lg px-3 py-2 text-[12.5px] font-mono-tech" />
            </div>
          </div>
          <div>
            <label class="block font-mono-tech text-[10px] uppercase text-text-muted mb-1">SMTP Password / App Password</label>
            <input id="mcSmtpPass" type="password" value="" placeholder="${mc.smtp_password_set ? "•••••••• (leave blank to keep)" : "Enter SMTP password"}" class="w-full bg-background border border-border rounded-lg px-3 py-2 text-[12.5px] font-mono-tech" />
          </div>

          <div class="pt-2 border-t border-border-subtle">
            <label class="block font-mono-tech text-[10px] uppercase text-text-muted mb-1">Global Build &amp; Release Recipients (comma-separated)</label>
            <input id="mcRecipients" value="${escapeHtml((mc.recipients || []).join(", "))}" class="w-full bg-background border border-border rounded-lg px-3 py-2 text-[12.5px] font-mono-tech" />
          </div>

          <div class="grid grid-cols-1 sm:grid-cols-2 gap-3">
            ${teamFields.map(([k, lbl]) => `
              <div>
                <label class="block font-mono-tech text-[10px] uppercase text-text-muted mb-1">${lbl} Emails</label>
                <input data-team-mail="${k}" value="${escapeHtml((te[k] || []).join(", "))}" class="w-full bg-background border border-border rounded-lg px-3 py-1.5 text-[12px] font-mono-tech" />
              </div>
            `).join("")}
          </div>

          <div class="pt-2 border-t border-border-subtle">
            <div class="font-mono-tech text-[10px] uppercase text-text-muted mb-2">Trigger Emails On Events</div>
            <div class="grid grid-cols-2 gap-2 text-[12px]">
              ${eventFlags.map(([ek, elbl]) => `
                <label class="flex items-center gap-2 cursor-pointer">
                  <input type="checkbox" data-mc-event="${ek}" ${ev[ek] !== false ? "checked" : ""} class="w-3.5 h-3.5 accent-primary" />
                  <span>${elbl}</span>
                </label>
              `).join("")}
            </div>
          </div>

          <div class="flex flex-wrap items-center justify-between gap-2 pt-3 border-t border-border-subtle">
            <div class="flex items-center gap-2">
              <input id="mcTestRecipient" placeholder="Test email (optional)" class="bg-background border border-border rounded-lg px-3 py-1.5 text-[12px] font-mono-tech w-48" />
              <button type="button" id="mcSendTestBtn" class="px-3 py-1.5 bg-surface hover:bg-surface-container border border-border rounded-lg text-[12.5px] font-medium cursor-pointer">Send Test</button>
            </div>
            <button type="submit" class="px-4 py-2 bg-primary hover:bg-primary-hover text-on-primary rounded-lg text-[13px] font-semibold cursor-pointer">Save Mail Config</button>
          </div>
        </form>

        <div class="lg:col-span-5 bg-surface border border-border rounded-xl p-5 space-y-3">
          <div>
            <div class="font-mono-tech text-[10.5px] uppercase text-text-muted">7-DAY TTL DISPATCH HISTORY</div>
            <h2 class="font-display text-[17px] font-semibold">Recent Email Notifications</h2>
          </div>
          <div class="space-y-2 max-h-[560px] overflow-y-auto">
            ${(state.mailLogs || []).map((ml) => `
              <div class="bg-background border border-border rounded-lg p-3 space-y-1">
                <div class="flex items-center justify-between text-[10.5px] font-mono-tech">
                  <span class="font-semibold text-accent">${escapeHtml(ml.event_type || "email")}</span>
                  <span class="px-1.5 py-0.5 rounded ${String(ml.status).includes("error") ? "bg-secondary/10 text-secondary" : "bg-success/10 text-success"}">${escapeHtml(ml.status || "logged")}</span>
                </div>
                <div class="text-[12.5px] font-semibold text-text-primary">${escapeHtml(ml.subject || "")}</div>
                <div class="font-mono-tech text-[10.5px] text-text-muted truncate">To: ${escapeHtml((ml.recipients || []).join(", "))}</div>
                <div class="font-mono-tech text-[10px] text-text-muted">${escapeHtml(formatDate(ml.sent_at))}</div>
              </div>
            `).join("") || `<div class="text-[12.5px] text-text-muted py-6 text-center">No emails dispatched yet. Save config or click Send Test.</div>`}
          </div>
        </div>
      </div>
    `;

    document.getElementById("ownMailForm")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      const splitEmails = (v) => String(v || "").split(",").map((s) => s.trim()).filter(Boolean);
      const team_emails = {};
      document.querySelectorAll("[data-team-mail]").forEach((inp) => {
        team_emails[inp.dataset.teamMail] = splitEmails(inp.value);
      });
      const events = {};
      document.querySelectorAll("[data-mc-event]").forEach((cb) => {
        events[cb.dataset.mcEvent] = cb.checked;
      });
      const payload = {
        enabled: document.getElementById("mcEnabled").checked,
        provider: document.getElementById("mcProvider").value,
        sender_email: document.getElementById("mcSender").value.trim(),
        reply_to: document.getElementById("mcReplyTo").value.trim(),
        smtp_host: document.getElementById("mcSmtpHost").value.trim(),
        smtp_port: Number(document.getElementById("mcSmtpPort").value || 587),
        smtp_user: document.getElementById("mcSmtpUser").value.trim(),
        recipients: splitEmails(document.getElementById("mcRecipients").value),
        team_emails,
        events,
      };
      const pw = document.getElementById("mcSmtpPass").value;
      if (pw) payload.smtp_password = pw;
      try {
        const res = await api.put("/api/owner/mail-config", payload);
        state.mailConfig = res.config || payload;
        showToast("Mail configuration saved (Super Admin)", "success");
        renderCurrentTab();
      } catch (err) { showToast(err.message, "error"); }
    });

    document.getElementById("mcSendTestBtn")?.addEventListener("click", async () => {
      try {
        const rec = document.getElementById("mcTestRecipient").value.trim();
        const res = await api.post("/api/owner/mail-config/test", { recipient: rec || null });
        showToast(`Test email dispatched (${res.status}) to ${(res.recipients || []).length} recipient(s)`, "success");
        const refreshed = await api.get("/api/owner/mail-config");
        state.mailLogs = refreshed.recent_logs || [];
        renderCurrentTab();
      } catch (err) { showToast(err.message, "error"); }
    });
    return;
  }

  // Audit tab
  const filtered = state.auditEvents.filter((ev) => {
    if (state.auditAction !== "ALL" && !String(ev.action || "").toUpperCase().includes(state.auditAction)) return false;
    if (state.auditSearch) {
      const q = state.auditSearch.toLowerCase();
      return (
        String(ev.username || "").toLowerCase().includes(q) ||
        String(ev.action || "").toLowerCase().includes(q) ||
        String(ev.details || "").toLowerCase().includes(q) ||
        String(ev.ip_address || "").toLowerCase().includes(q)
      );
    }
    return true;
  });

  const actionOpts = [
    ["ALL", "All Actions"],
    ["LOGIN", "Logins"],
    ["SESSION_TAKEOVER", "Session Takeovers"],
    ["OWNER_CREATE_USER", "Owner Create User"],
    ["OWNER_UPDATE_USER", "Owner Update/Rename"],
    ["OWNER_DELETE_USER", "Owner Delete User"],
    ["OWNER_REVOKE_SESSION", "Revoked Sessions"],
    ["DEPLOY_BLOCKED", "Blocked Deploys"],
    ["TRIGGER_JENKINS_DEPLOY", "Jenkins Deploys"],
    ["START_INFRA", "Infra Starts"],
    ["OWNER_ROTATE_LOGS", "Log Rotations"],
  ];

  root.innerHTML = `
    <div class="bg-surface border border-border rounded-xl p-5 space-y-4">
      <div class="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 class="font-display text-[17px] font-semibold text-text-primary">7-Day IST Rolling Audit Trail (${filtered.length})</h2>
          <p class="text-[12.5px] text-text-secondary">Automatic Saturday IST archival + TTL pruning preserves DynamoDB 25 GB Free Tier.</p>
        </div>
        <div class="flex flex-wrap items-center gap-2">
          <select id="ownAuditAction" class="bg-background border border-border rounded-lg px-2.5 py-1.5 text-[12.5px] font-mono-tech">
            ${actionOpts.map(([v, l]) => `<option value="${v}" ${state.auditAction === v ? "selected" : ""}>${l}</option>`).join("")}
          </select>
          <input id="ownAuditSearch" value="${escapeHtml(state.auditSearch)}" placeholder="Search user, IP, action..." class="bg-background border border-border rounded-lg px-3 py-1.5 text-[12.5px]" />
          <button type="button" id="ownExportAuditCsvBtn" class="px-3 py-1.5 bg-surface hover:bg-surface-container border border-border rounded-lg text-[12.5px] font-medium cursor-pointer">Export CSV</button>
          <button type="button" id="ownRotateLogsBtn" class="px-3 py-1.5 bg-primary text-on-primary rounded-lg text-[12.5px] font-medium cursor-pointer">Rotate Archive Now</button>
        </div>
      </div>
      <div class="overflow-x-auto max-h-[520px]">
        <table class="w-full text-left text-[12.5px]">
          <thead class="bg-background border-b border-border font-mono-tech text-[10.5px] uppercase text-text-muted">
            <tr><th class="px-3 py-2.5">Timestamp (IST)</th><th class="px-3 py-2.5">Actor</th><th class="px-3 py-2.5">Action</th><th class="px-3 py-2.5">Details</th><th class="px-3 py-2.5">Client IP</th></tr>
          </thead>
          <tbody class="divide-y divide-border-subtle font-mono-tech text-[11.5px]">
            ${filtered.map((ev) => `
              <tr>
                <td class="px-3 py-2 whitespace-nowrap text-text-muted">${escapeHtml(formatDate(ev.timestamp))}</td>
                <td class="px-3 py-2 font-semibold text-text-primary">${escapeHtml(ev.username)}</td>
                <td class="px-3 py-2"><span class="px-1.5 py-0.5 rounded bg-background border border-border">${escapeHtml(ev.action)}</span></td>
                <td class="px-3 py-2 font-sans text-[12.5px] text-text-secondary">${escapeHtml(ev.details || ev.detail || "")}</td>
                <td class="px-3 py-2 text-text-muted">${escapeHtml(ev.ip_address || ev.ip || "—")}</td>
              </tr>
            `).join("") || '<tr><td colspan="5" class="py-8 text-center text-text-muted">No matching audit entries in 7-day IST window.</td></tr>'}
          </tbody>
        </table>
      </div>
    </div>
  `;
}

// ─── User Create / Edit / In-Place Rename Modal ────────────────

function openUserModal(user = null) {
  const isEdit = !!user;
  document.getElementById("usrEditId").value = user ? user.id : "";
  document.getElementById("userModalKicker").textContent = isEdit ? `EDIT / RENAME USER · ${user.username}` : "NEW CONTROL PLANE USER";
  document.getElementById("userModalTitle").textContent = isEdit ? `Edit ${user.username}` : "Create User";
  document.getElementById("usrUsername").value = user ? user.username : "";
  document.getElementById("usrDisplayName").value = user ? (user.display_name || "") : "";
  document.getElementById("usrRole").value = user ? (user.role || "user") : "user";
  document.getElementById("usrPassword").value = "";
  document.getElementById("usrPassword").required = !isEdit;
  document.getElementById("usrPwdHint").textContent = isEdit ? "(leave blank to keep)" : "(required)";
  document.getElementById("usrTech").value = user ? (user.technology || "") : "";
  document.getElementById("usrTitle").value = user ? (user.title || "") : "";
  document.getElementById("usrEmails").value = user ? ((user.emails || [user.email]).filter(Boolean).join(", ")) : "";
  document.getElementById("usrActive").checked = user ? (user.is_active !== false) : true;

  const allowedJobs = new Set(user?.allowed_jobs || []);
  document.getElementById("usrJobsCheckboxes").innerHTML = `
    <label class="flex items-center gap-2 font-mono-tech"><input type="checkbox" class="usr-job-cb accent-primary" value="*" ${allowedJobs.has("*") ? "checked" : ""}/> <span>* (All Pipelines)</span></label>
    ${state.jobs.map((j) => `
      <label class="flex items-center gap-2"><input type="checkbox" class="usr-job-cb accent-primary" value="${escapeHtml(j.pipeline_key)}" ${allowedJobs.has(j.pipeline_key) ? "checked" : ""}/> <span>${escapeHtml(j.label)} <code class="font-mono-tech text-[10px] text-text-muted">(${escapeHtml(j.technology)})</code></span></label>
    `).join("")}
  `;

  const assignedSrvs = new Set(user?.assigned_servers || []);
  document.getElementById("usrServersCheckboxes").innerHTML = state.servers.map((s) => `
    <label class="flex items-center gap-2"><input type="checkbox" class="usr-srv-cb accent-primary" value="${escapeHtml(s.instance_id)}" ${assignedSrvs.has(s.instance_id) ? "checked" : ""}/> <span class="truncate">${escapeHtml(s.display_name)} <code class="font-mono-tech text-[10px] text-text-muted">${escapeHtml(s.instance_id)}</code></span></label>
  `).join("");

  const role = user?.role || "user";
  const perms = user?.permissions || state.roleDefaults[role] || {};
  renderPermissionsMatrix(perms);

  openModal("ownerUserModal");
}

function renderPermissionsMatrix(permsMap) {
  document.getElementById("usrPermissionsGrid").innerHTML = state.catalog.map((p) => {
    const checked = !!permsMap[p.key];
    return `
      <label class="flex items-start gap-2 p-2 bg-surface border border-border-subtle rounded-lg cursor-pointer hover:border-border">
        <input type="checkbox" class="usr-perm-cb accent-primary mt-0.5" value="${escapeHtml(p.key)}" ${checked ? "checked" : ""} />
        <div>
          <div class="font-medium text-text-primary leading-tight">${escapeHtml(p.label)}</div>
          <div class="font-mono-tech text-[10px] text-text-muted">${escapeHtml(p.key)}</div>
        </div>
      </label>
    `;
  }).join("");
}

document.getElementById("usrRole").addEventListener("change", (e) => {
  const role = e.target.value;
  if (!document.getElementById("usrEditId").value) {
    renderPermissionsMatrix(state.roleDefaults[role] || {});
  }
});

document.getElementById("applyRoleDefaultsBtn").addEventListener("click", () => {
  const role = document.getElementById("usrRole").value;
  renderPermissionsMatrix(state.roleDefaults[role] || {});
});

document.getElementById("ownerUserForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const editId = document.getElementById("usrEditId").value;
  const usernameVal = document.getElementById("usrUsername").value.trim();
  const emailsRaw = document.getElementById("usrEmails").value.split(",").map((s) => s.trim()).filter(Boolean);
  const allowed_jobs = Array.from(document.querySelectorAll(".usr-job-cb:checked")).map((c) => c.value);
  const assigned_servers = Array.from(document.querySelectorAll(".usr-srv-cb:checked")).map((c) => c.value);
  const permissions = {};
  document.querySelectorAll(".usr-perm-cb").forEach((c) => { permissions[c.value] = c.checked; });

  const body = {
    display_name: document.getElementById("usrDisplayName").value.trim() || usernameVal,
    role: document.getElementById("usrRole").value,
    technology: document.getElementById("usrTech").value,
    title: document.getElementById("usrTitle").value.trim() || undefined,
    email: emailsRaw[0] || `${usernameVal}@xenon.io`,
    emails: emailsRaw.length ? emailsRaw : [`${usernameVal}@xenon.io`],
    allowed_jobs,
    assigned_servers,
    permissions,
    is_active: document.getElementById("usrActive").checked,
  };
  const pwd = document.getElementById("usrPassword").value;
  if (pwd) body.password = pwd;

  try {
    if (editId) {
      const existing = state.users.find((u) => u.id === editId);
      if (existing && usernameVal !== existing.username) {
        body.new_username = usernameVal;
      }
      await api.put(`/api/owner/users/${editId}`, body);
      showToast(`Updated account ${usernameVal}`, "success");
    } else {
      body.username = usernameVal;
      body.password = pwd || "XenonDev123!";
      await api.post("/api/owner/users", body);
      showToast(`Created user ${usernameVal}`, "success");
    }
    closeModal("ownerUserModal");
    await loadAllOwnerData();
  } catch (err) {
    showToast(err.message, "error");
  }
});

// ─── Event Delegation ───────────────────────────────────────────

document.getElementById("openCreateUserModalBtn").addEventListener("click", () => openUserModal(null));
document.getElementById("ownerRefreshBtn").addEventListener("click", loadAllOwnerData);

document.querySelectorAll("[data-owner-tab]").forEach((btn) => {
  btn.addEventListener("click", () => {
    state.tab = btn.dataset.ownerTab;
    renderCurrentTab();
  });
});

document.getElementById("ownerTabRoot").addEventListener("click", async (e) => {
  const editBtn = e.target.closest("[data-usr-edit]");
  if (editBtn) {
    const u = state.users.find((x) => x.id === editBtn.dataset.usrEdit);
    if (u) openUserModal(u);
    return;
  }

  const revBtn = e.target.closest("[data-usr-revoke]");
  if (revBtn) {
    try {
      const res = await api.post(`/api/owner/users/${revBtn.dataset.usrRevoke}/revoke-session`, {});
      showToast(res.message || "Sessions revoked", "success");
      await loadAllOwnerData();
    } catch (err) { showToast(err.message, "error"); }
    return;
  }

  const delBtn = e.target.closest("[data-usr-delete]");
  if (delBtn) {
    const u = state.users.find((x) => x.id === delBtn.dataset.usrDelete);
    const ok = await showConfirm({
      title: `Delete ${u?.username || "User"}?`,
      message: "This permanently deletes the account and immediately revokes all active JWT sessions.",
      confirmText: "Delete Permanently",
      type: "danger",
    });
    if (!ok) return;
    try {
      await api.delete(`/api/owner/users/${delBtn.dataset.usrDelete}`);
      showToast(`Deleted user ${u?.username || ""}`, "warning");
      await loadAllOwnerData();
    } catch (err) { showToast(err.message, "error"); }
    return;
  }

  if (e.target.id === "ownRefreshCeBtn") {
    try {
      state.costSummary = await api.get("/api/metrics/cost-summary?refresh_ce=true");
      showToast("Cost Explorer cache refreshed cleanly", "success");
      renderCurrentTab();
    } catch (err) { showToast(err.message, "error"); }
    return;
  }

  if (e.target.id === "ownRotateLogsBtn") {
    try {
      const res = await api.post("/api/owner/audit/rotate", {});
      showToast(`Log rotation finished (audit archived: ${res.audit_archived}, history archived: ${res.history_archived})`, "success");
      await loadAllOwnerData();
    } catch (err) { showToast(err.message, "error"); }
    return;
  }

  if (e.target.id === "ownExportAuditCsvBtn") {
    const filtered = state.auditEvents.filter((ev) => {
      if (state.auditAction !== "ALL" && !String(ev.action || "").toUpperCase().includes(state.auditAction)) return false;
      if (state.auditSearch) {
        const q = state.auditSearch.toLowerCase();
        return (
          String(ev.username || "").toLowerCase().includes(q) ||
          String(ev.action || "").toLowerCase().includes(q) ||
          String(ev.details || "").toLowerCase().includes(q) ||
          String(ev.ip_address || "").toLowerCase().includes(q)
        );
      }
      return true;
    });
    const csvCell = (v) => `"${String(v ?? "").replace(/"/g, '""')}"`;
    const rows = [
      ["Timestamp (UTC)", "Actor", "Action", "Details", "Client IP"].map(csvCell).join(","),
      ...filtered.map((ev) => [
        ev.timestamp || "",
        ev.username || "",
        ev.action || "",
        ev.details || ev.detail || "",
        ev.ip_address || ev.ip || "",
      ].map(csvCell).join(",")),
    ];
    downloadText("xenon-audit-7d-ist.csv", rows.join("\n"), "text/csv");
    showToast(`Exported ${filtered.length} audit events cleanly`, "success");
  }
});

let _costTimer = null;
async function _refreshCostLive() {
  try {
    const cs = await api.get(
      `/api/metrics/cost-summary?users=${state.costInputs.users}&deploys_per_month=${state.costInputs.deploys}&log_gb=${state.costInputs.logGb}&use_cost_explorer=${state.costInputs.useCe}`
    );
    state.costSummary = cs;
    renderKpis();
    const head = document.getElementById("ownCostTabHeadline");
    if (head) head.textContent = `Control Plane AWS Hosting Bill: $${Number(cs.xenon_hosting_monthly_usd || 0).toFixed(2)}/mo`;
    const ben = document.getElementById("ownCostNetBenefit");
    if (ben) ben.textContent = `$${Number(cs.net_monthly_benefit_usd || 0).toLocaleString()}/mo`;
    const itemsEl = document.getElementById("ownCostItemsList");
    if (itemsEl) {
      itemsEl.innerHTML = (cs.items || []).map((it) => `
        <div class="p-3 bg-background border border-border rounded-lg flex items-center justify-between">
          <div>
            <div class="text-[13px] font-semibold text-text-primary">${escapeHtml(it.service)}</div>
            <div class="font-mono-tech text-[11px] text-text-muted">${escapeHtml(it.usage)} · <span>${escapeHtml(it.free_tier)}</span></div>
          </div>
          <div class="font-mono-tech text-[14px] font-semibold ${Number(it.monthly_usd) === 0 ? "text-success" : "text-text-primary"}">$${Number(it.monthly_usd).toFixed(2)}</div>
        </div>
      `).join("");
    }
  } catch (err) {
    showToast(err.message, "error");
  }
}

document.getElementById("ownerTabRoot").addEventListener("input", (e) => {
  if (e.target.id === "ownAuditSearch") {
    state.auditSearch = e.target.value;
    renderCurrentTab();
    return;
  }
  if (e.target.id === "ownCostUsersSlider") {
    state.costInputs.users = Number(e.target.value);
    const lbl = document.getElementById("ownCostUsersVal");
    if (lbl) lbl.textContent = String(state.costInputs.users);
    clearTimeout(_costTimer);
    _costTimer = setTimeout(_refreshCostLive, 120);
    return;
  }
  if (e.target.id === "ownCostDeploysSlider") {
    state.costInputs.deploys = Number(e.target.value);
    const lbl = document.getElementById("ownCostDeploysVal");
    if (lbl) lbl.textContent = String(state.costInputs.deploys);
    clearTimeout(_costTimer);
    _costTimer = setTimeout(_refreshCostLive, 120);
    return;
  }
  if (e.target.id === "ownCostLogSlider") {
    state.costInputs.logGb = Number(e.target.value);
    const lbl = document.getElementById("ownCostLogVal");
    if (lbl) lbl.textContent = String(state.costInputs.logGb);
    clearTimeout(_costTimer);
    _costTimer = setTimeout(_refreshCostLive, 120);
  }
});

document.getElementById("ownerTabRoot").addEventListener("change", (e) => {
  if (e.target.id === "ownCostCeToggle") {
    state.costInputs.useCe = !!e.target.checked;
    _refreshCostLive();
    return;
  }
  if (e.target.id === "ownAuditAction") {
    state.auditAction = e.target.value;
    renderCurrentTab();
  }
});

loadAllOwnerData();
}
