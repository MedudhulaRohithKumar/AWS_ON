import { api, escapeHtml, showToast } from "./api.js";
import { initShell } from "./shell.js";

await initShell({ activePage: "traffic" });

const fmt = (n) => Number(n || 0).toLocaleString();

let monitors = [];

async function loadMonitors() {
  try {
    const res = await api.get("/api/traffic/monitors");
    monitors = res.monitors || [];
    const host = document.getElementById("tfMonitorsList");
    host.innerHTML = monitors.map((m) => `
      <div class="inline-flex items-center gap-1 rounded-full bg-background border border-border px-2.5 py-1 text-[11.5px] font-mono-tech">
        <button type="button" data-mon-id="${escapeHtml(m.id)}" class="hover:text-accent cursor-pointer font-medium text-text-primary">${escapeHtml(m.label)} <span class="text-text-muted">(${escapeHtml(m.environment)})</span></button>
        <button type="button" data-del-mon="${escapeHtml(m.id)}" title="Remove" class="text-text-muted hover:text-secondary cursor-pointer ml-1">×</button>
      </div>
    `).join("");

    host.querySelectorAll("[data-mon-id]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const m = monitors.find((x) => x.id === btn.dataset.monId);
        if (!m) return;
        document.getElementById("tfUrlInput").value = m.url;
        document.getElementById("tfAclInput").value = m.web_acl_name || "";
        document.getElementById("tfDistInput").value = m.distribution_id || "";
        document.getElementById("tfScopeSelect").value = m.waf_scope || "CLOUDFRONT";
        runFetch();
      });
    });

    host.querySelectorAll("[data-del-mon]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        try {
          await api.delete(`/api/traffic/monitors/${btn.dataset.delMon}`);
          showToast("Removed saved URL monitor", "success");
          loadMonitors();
        } catch (err) { showToast(err.message, "error"); }
      });
    });

    if (monitors.length && !document.getElementById("tfUrlInput").value) {
      document.getElementById("tfUrlInput").value = monitors[0].url;
      document.getElementById("tfAclInput").value = monitors[0].web_acl_name || "";
      document.getElementById("tfDistInput").value = monitors[0].distribution_id || "";
      document.getElementById("tfScopeSelect").value = monitors[0].waf_scope || "CLOUDFRONT";
      runFetch();
    }
  } catch (err) {
    showToast(err.message || "Failed to load saved URLs", "error");
  }
}

async function runFetch(refresh = false) {
  const url = document.getElementById("tfUrlInput").value.trim();
  if (!url) return;
  const params = new URLSearchParams({
    url,
    range: document.getElementById("tfRangeSelect").value,
    web_acl_name: document.getElementById("tfAclInput").value.trim(),
    distribution_id: document.getElementById("tfDistInput").value.trim(),
    waf_scope: document.getElementById("tfScopeSelect").value,
    refresh: refresh ? "true" : "false",
  });
  try {
    const data = await api.get(`/api/traffic/query?${params.toString()}`);
    renderMetrics(data);
  } catch (err) {
    showToast(err.message || "Failed to fetch WAF/CloudFront metrics", "error");
  }
}

function renderMetrics(data) {
  const waf = data.waf || {};
  const cf = data.cloudfront || {};
  const total = Math.max(1, waf.total_requests || 0);

  const badge = document.getElementById("tfSourceBadge");
  if (data.source === "aws_waf_cloudfront_live") {
    badge.className = "font-mono-tech text-[11px] px-2.5 py-1 rounded-full bg-success/10 text-success font-semibold";
    badge.textContent = "AWS LIVE TELEMETRY";
  } else {
    badge.className = "font-mono-tech text-[11px] px-2.5 py-1 rounded-full bg-accent/10 text-accent font-semibold";
    badge.textContent = data.cached ? "SANDBOX · CACHED" : "LOCAL SANDBOX";
  }

  document.getElementById("tfTotalReq").textContent = fmt(waf.total_requests);
  document.getElementById("tfHostSub").textContent = data.host || "—";
  document.getElementById("tfAllowed").textContent = fmt(waf.allowed_requests);
  document.getElementById("tfAllowedPct").textContent = `${((waf.allowed_requests / total) * 100).toFixed(1)}% pass`;
  document.getElementById("tfBlocked").textContent = fmt(waf.blocked_requests);
  document.getElementById("tfBlockedPct").textContent = `${waf.block_rate_pct ?? 0}% block rate`;
  document.getElementById("tfManaged").textContent = fmt(waf.managed_rule_matches);
  document.getElementById("tfCounted").textContent = `${fmt(waf.counted_requests)} counted`;
  document.getElementById("tfCaptcha").textContent = fmt(waf.captcha_requests);
  document.getElementById("tfCaptchaSub").textContent = `${fmt(waf.captcha_passed)} pass / ${fmt(waf.captcha_failed)} fail`;
  document.getElementById("tfChallenge").textContent = fmt(waf.challenge_requests);
  document.getElementById("tfChallengeSub").textContent = `${fmt(waf.challenge_passed)} pass / ${fmt(waf.challenge_failed)} fail`;

  document.getElementById("tfCfDistId").textContent = cf.distribution_id || "—";
  document.getElementById("tfCfCache").textContent = `${cf.cache_hit_ratio_pct ?? 0}%`;
  document.getElementById("tfCfErr").textContent = `${cf.total_error_rate_pct ?? 0}%`;
  document.getElementById("tfCfDown").textContent = `${cf.bytes_downloaded_gb ?? 0} GB`;
  document.getElementById("tfCfUp").textContent = `${cf.bytes_uploaded_gb ?? 0} GB`;

  const cfTotal = Math.max(1, cf.total_requests || 0);
  const statusRows = [
    { label: "2xx Success", val: cf.requests_2xx, col: "bg-success" },
    { label: "3xx Redirect", val: cf.requests_3xx, col: "bg-accent" },
    { label: "4xx Client Err", val: cf.requests_4xx, col: "bg-amber-500" },
    { label: "5xx Server Err", val: cf.requests_5xx, col: "bg-secondary" },
  ];
  document.getElementById("tfCfStatusBars").innerHTML = statusRows.map((r) => {
    const pct = ((r.val || 0) / cfTotal) * 100;
    return `
      <div>
        <div class="flex justify-between text-[11.5px] font-mono-tech mb-1">
          <span class="text-text-secondary">${r.label}</span>
          <span class="text-text-primary font-medium">${fmt(r.val)} (${pct.toFixed(1)}%)</span>
        </div>
        <div class="w-full h-1.5 bg-surface-container rounded-full overflow-hidden">
          <div class="${r.col} h-full rounded-full" style="width:${Math.max(pct > 0 ? 1.5 : 0, pct)}%"></div>
        </div>
      </div>
    `;
  }).join("");

  // Timeline Bars
  const tl = data.timeline || [];
  const maxReq = Math.max(1, ...tl.map((b) => b.requests || 0));
  document.getElementById("tfChart").innerHTML = tl.length ? tl.map((b) => {
    const allowH = Math.max(2, Math.round(((b.allowed || 0) / maxReq) * 100));
    const blkH = Math.max(b.blocked ? 2 : 0, Math.round(((b.blocked || 0) / maxReq) * 100));
    return `
      <div class="flex-1 flex flex-col justify-end h-full group" title="${escapeHtml(b.label)}: ${fmt(b.allowed)} allowed, ${fmt(b.blocked)} blocked">
        <div class="w-full bg-secondary rounded-t-sm opacity-90" style="height:${blkH}%"></div>
        <div class="w-full bg-primary group-hover:bg-accent transition-colors" style="height:${allowH}%"></div>
      </div>
    `;
  }).join("") : '<div class="text-[12.5px] text-text-muted m-auto">No time-series buckets returned</div>';

  const lbls = document.getElementById("tfChartLabels");
  if (tl.length >= 2) {
    lbls.innerHTML = `<span>${escapeHtml(tl[0].label)}</span><span>${escapeHtml(tl[Math.floor(tl.length / 2)].label)}</span><span>${escapeHtml(tl[tl.length - 1].label)}</span>`;
  } else {
    lbls.innerHTML = "";
  }

  // Managed Rules Table
  document.getElementById("tfAclBadge").textContent = `${waf.scope || "CLOUDFRONT"} · ${waf.web_acl_name || "ALL"}`;
  const rules = waf.managed_rules || [];
  document.getElementById("tfRulesBody").innerHTML = rules.length ? rules.map((r) => {
    const pill = r.action === "Block"
      ? "bg-secondary/10 text-secondary"
      : (r.action === "CAPTCHA" ? "bg-amber-100 text-amber-800" : "bg-accent/10 text-accent");
    return `
      <tr>
        <td class="py-2.5 pr-4 font-mono-tech font-medium text-text-primary">${escapeHtml(r.rule_name)}</td>
        <td class="py-2.5 pr-4"><span class="font-mono-tech text-[10.5px] font-semibold px-2 py-0.5 rounded ${pill}">${escapeHtml(r.action)}</span></td>
        <td class="py-2.5 pr-4 font-mono-tech">${fmt(r.hits)}</td>
        <td class="py-2.5 w-48">
          <div class="flex items-center gap-2">
            <div class="flex-1 h-1.5 bg-surface-container rounded-full overflow-hidden"><div class="bg-primary h-full rounded-full" style="width:${r.pct_of_events}%"></div></div>
            <span class="font-mono-tech text-[11px] text-text-muted w-10 text-right">${r.pct_of_events}%</span>
          </div>
        </td>
      </tr>
    `;
  }).join("") : '<tr><td colspan="4" class="py-4 text-text-muted text-[12.5px]">Live AWS mode aggregates WebACL-level rules. Configure rule-level metrics to populate individual groups.</td></tr>';

  document.getElementById("tfSourceNote").textContent = data.source_note || "";
}

document.getElementById("tfQueryForm").addEventListener("submit", (e) => {
  e.preventDefault();
  runFetch(true);
});

document.getElementById("tfRangeSelect").addEventListener("change", () => runFetch(false));

document.getElementById("tfSaveMonitorBtn").addEventListener("click", async () => {
  const url = document.getElementById("tfUrlInput").value.trim();
  if (!url) return showToast("Enter an application URL first", "error");
  try {
    await api.post("/api/traffic/monitors", {
      url,
      web_acl_name: document.getElementById("tfAclInput").value.trim(),
      distribution_id: document.getElementById("tfDistInput").value.trim(),
      waf_scope: document.getElementById("tfScopeSelect").value,
      environment: "UAT",
    });
    showToast("Saved URL to traffic monitors", "success");
    loadMonitors();
  } catch (err) {
    showToast(err.message, "error");
  }
});

loadMonitors();
