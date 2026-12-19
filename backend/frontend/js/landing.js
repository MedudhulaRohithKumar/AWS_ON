import {
  api,
  closeModal,
  escapeHtml,
  isLoggedIn,
  openModal,
  showToast,
  startDemoSession,
} from "./api.js";

// Update header CTA if already signed in
const navAuthLink = document.getElementById("navAuthLink");
if (isLoggedIn() && navAuthLink) {
  navAuthLink.textContent = "Open Console →";
  navAuthLink.href = "dashboard.html";
}

// Hydrate live public stats (Zero duplicate numbers)
api.get("/api/public/stats")
  .then((stats) => {
    if (!stats) return;
    const set = (id, val) => {
      const el = document.getElementById(id);
      if (el && val !== undefined && val !== null) el.textContent = val;
    };
    set("statFleetNodes", String(stats.fleet_nodes_count ?? 14));
    set("statMonthlySavings", `$${Number(stats.monthly_savings_usd || 1840).toLocaleString()}`);
    set("statXenonCost", `$${Number(stats.xenon_hosting_monthly_usd ?? 1.32).toFixed(2)}`);
    set("statDdbFootprint", `${Number(stats.dynamodb_used_mb ?? 0.04).toFixed(2)} MB`);
  })
  .catch(() => {});

document.getElementById("dismissAnnouncementBtn")?.addEventListener("click", () => {
  document.getElementById("announcementBar")?.classList.add("hidden");
});

// Launch sandbox
document.querySelectorAll("[data-launch-sandbox]").forEach((btn) => {
  btn.addEventListener("click", async () => {
    if (isLoggedIn()) {
      window.location.href = "dashboard.html";
      return;
    }
    const orig = btn.textContent;
    btn.disabled = true;
    btn.textContent = "Provisioning sandbox…";
    try {
      await startDemoSession("owner");
      showToast("Xenon sandbox session activated", "success", 1800);
      window.location.href = "dashboard.html";
    } catch (err) {
      showToast(err.message || "Please sign in to continue", "info");
      window.location.href = "login.html";
    } finally {
      btn.disabled = false;
      btn.textContent = orig;
    }
  });
});

// ─── Stacked Scroller Animation & Navigation ────────────────────
const stackCards = Array.from(document.querySelectorAll(".xn-stack-card"));
const stackJumpBtns = Array.from(document.querySelectorAll("[data-stack-jump]"));

function updateStackDepth() {
  if (!stackCards.length) return;
  let activeIdx = 0;
  stackCards.forEach((card, idx) => {
    const rect = card.getBoundingClientRect();
    const stickyTop = 74 + idx * 18;
    const isPinned = rect.top <= stickyTop + 6;
    card.classList.toggle("is-stacked", isPinned);

    if (isPinned) activeIdx = idx;
    // Scale slightly back as later cards approach top
    let nextDepth = 0;
    for (let j = idx + 1; j < stackCards.length; j++) {
      const nextRect = stackCards[j].getBoundingClientRect();
      if (nextRect.top < window.innerHeight * 0.72) {
        nextDepth += Math.min(1, (window.innerHeight * 0.72 - nextRect.top) / 280);
      }
    }
    const scale = Math.max(0.93, 1 - nextDepth * 0.018);
    card.style.transform = `scale(${scale.toFixed(4)})`;
  });

  stackJumpBtns.forEach((b) => {
    const idx = Number(b.dataset.stackJump);
    b.className = idx === activeIdx
      ? "px-2.5 py-1 rounded-full bg-primary text-on-primary cursor-pointer transition-colors"
      : "px-2.5 py-1 rounded-full bg-surface border border-border text-text-secondary hover:text-text-primary cursor-pointer transition-colors";
  });
}

stackJumpBtns.forEach((btn) => {
  btn.addEventListener("click", () => {
    const idx = Number(btn.dataset.stackJump);
    const target = stackCards[idx];
    if (target) {
      const top = target.getBoundingClientRect().top + window.scrollY - (80 + idx * 14);
      window.scrollTo({ top, behavior: "smooth" });
    }
  });
});

window.addEventListener("scroll", updateStackDepth, { passive: true });
window.addEventListener("resize", updateStackDepth, { passive: true });
updateStackDepth();

// ─── Dynamic Inbuilt Xenon AWS Cost Estimator ───────────────────
const devsSlider = document.getElementById("roiDevsSlider");
const deploysSlider = document.getElementById("roiDeploysSlider");
const useCeToggle = document.getElementById("roiUseCeToggle");

async function refreshCostEstimate() {
  const users = Number(devsSlider?.value || 25);
  const deploys = Number(deploysSlider?.value || 450);
  const useCe = useCeToggle ? useCeToggle.checked : true;

  document.getElementById("roiDevsLabel").textContent = `${users} Engineers`;
  document.getElementById("roiDeploysLabel").textContent = `${deploys} Deploys`;

  try {
    const data = await api.get(
      `/api/public/cost-estimate?users=${users}&deploys_per_month=${deploys}&use_cost_explorer=${useCe}`
    );
    document.getElementById("roiXenonCostValue").textContent = `$${Number(data.xenon_hosting_monthly_usd || 0).toFixed(2)}`;
    document.getElementById("roiSavingsValue").textContent = `$${Math.round(Number(data.net_monthly_benefit_usd || 0)).toLocaleString()}`;
    const listEl = document.getElementById("landingCostBreakdown");
    if (listEl) {
      listEl.innerHTML = (data.items || []).map((item) => `
        <div class="flex items-center justify-between py-1.5 border-b border-border-subtle last:border-b-0">
          <div>
            <div class="font-medium text-text-primary">${escapeHtml(item.service)}</div>
            <div class="font-mono-tech text-[10.5px] text-text-muted">${escapeHtml(item.usage)}</div>
          </div>
          <div class="font-mono-tech font-semibold ${Number(item.monthly_usd) === 0 ? "text-success" : "text-text-primary"}">
            $${Number(item.monthly_usd).toFixed(2)}
          </div>
        </div>
      `).join("");
    }
  } catch { /* fallback silently if offline */ }
}

devsSlider?.addEventListener("input", refreshCostEstimate);
deploysSlider?.addEventListener("input", refreshCostEstimate);
useCeToggle?.addEventListener("change", refreshCostEstimate);
refreshCostEstimate();

// ─── Modals ─────────────────────────────────────────────────────
function showLandingModal(kicker, title, htmlBody) {
  document.getElementById("landingModalKicker").textContent = kicker;
  document.getElementById("landingModalTitle").textContent = title;
  document.getElementById("landingModalBody").innerHTML = htmlBody;
  openModal("landingInfoModal");
}

function openChangelog() {
  showLandingModal(
    "XENON v3.0 ARCHITECTURE",
    "What's New in Xenon",
    `
      <div class="bg-background border border-border rounded-lg p-3.5 space-y-1">
        <div class="font-mono-tech text-[11px] font-semibold text-secondary">8 SEPARATE AWS LAMBDAS + DYNAMODB 25 GB</div>
        <p class="text-[13px] text-text-primary">Each module deploys to its own isolated Lambda function behind HTTP API Gateway while sharing a TTL-bounded DynamoDB Free Tier table.</p>
      </div>
      <div class="bg-background border border-border rounded-lg p-3.5 space-y-1">
        <div class="font-mono-tech text-[11px] font-semibold text-success">OWNER PORTAL &amp; 16-KEY GRANULAR RBAC</div>
        <p class="text-[13px] text-text-primary">Owner-only control plane for user creation, in-place renames, Java/.NET infra scoping, session revocation, and 7-day IST audit logs.</p>
      </div>
      <div class="bg-background border border-border rounded-lg p-3.5 space-y-1">
        <div class="font-mono-tech text-[11px] font-semibold text-accent">FULL JENKINS DEPLOYMENT ENGINE</div>
        <p class="text-[13px] text-text-primary">SVN regex validation, atomic deploy locks, HMAC check-ins, 3-strategy terminal stage log caching, and 5-build log retention.</p>
      </div>
    `
  );
}

document.getElementById("openChangelogBtn")?.addEventListener("click", openChangelog);
document.getElementById("openDemoModalBtn")?.addEventListener("click", openChangelog);
document.getElementById("footerChangelogBtn")?.addEventListener("click", openChangelog);

document.getElementById("openLandingSearchBtn")?.addEventListener("click", () => {
  showLandingModal(
    "QUICK NAVIGATION",
    "Jump to a Xenon Module",
    `
      <div class="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
        ${[
          ["dashboard.html", "Overview Dashboard", "Dynamic CloudWatch & fleet savings"],
          ["servers.html", "UAT & Dev Servers", "EC2/RDS +2h TTL & Infra Registry"],
          ["pipelines.html", "Jenkins CI/CD", "SVN triggers, locks & stage logs"],
          ["workflows.html", "Team Workflows", "6-team DB-gated release flow"],
          ["ai-doctor.html", "AI Log Doctor", "RCA workbench & config patches"],
          ["owner.html", "Owner Portal", "Users, RBAC, DynamoDB & AWS cost"],
        ].map(([href, title, desc]) => `
          <a href="${escapeHtml(href)}" class="block p-3 bg-background border border-border rounded-lg hover:border-primary transition-colors">
            <div class="font-display font-semibold text-[13.5px] text-text-primary">${escapeHtml(title)} →</div>
            <div class="text-[11.5px] text-text-secondary mt-0.5">${escapeHtml(desc)}</div>
          </a>
        `).join("")}
      </div>
    `
  );
});

document.getElementById("closeLandingModalBtn")?.addEventListener("click", () => closeModal("landingInfoModal"));
document.getElementById("landingModalDismissBtn")?.addEventListener("click", () => closeModal("landingInfoModal"));
document.getElementById("landingInfoModal")?.addEventListener("click", (e) => {
  if (e.target.id === "landingInfoModal") closeModal("landingInfoModal");
});

document.getElementById("newsletterForm")?.addEventListener("submit", async (e) => {
  e.preventDefault();
  const emailInput = document.getElementById("newsletterEmail");
  const btn = document.getElementById("newsletterBtn");
  const email = emailInput.value.trim();
  if (!email) return;

  btn.disabled = true;
  btn.textContent = "Saving…";
  try {
    const res = await api.post("/api/public/newsletter", { email });
    showToast(res.message || "Subscribed to Xenon Changelog", "success");
    emailInput.value = "";
  } catch (err) {
    showToast(err.message || "Could not subscribe", "error");
  } finally {
    btn.disabled = false;
    btn.textContent = "Subscribe";
  }
});
