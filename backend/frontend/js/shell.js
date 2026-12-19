/**
 * Xenon Shared App Shell Controller
 * --------------------------------
 * - Wires the 3D Left Sidebar Open/Close swing animation (persisted in localStorage)
 * - Injects Owner Portal link ONLY when `user.role === "owner"`
 * - Hydrates user header & crisp monogram initials badge
 * - Wires cluster switcher, ENV selector, global search, notifications & live Server Power
 */
import {
  api,
  bindAvatarFallbacks,
  debounce,
  escapeHtml,
  getInitials,
  getUser,
  hasPermission,
  isLoggedIn,
  logout,
  relativeTime,
  requireAuth,
  setUser,
  showConfirm,
  showToast,
} from "./api.js";

const CLUSTERS = [
  { label: "CLUSTER US-EAST", value: "us-east-k8s-staging" },
  { label: "CLUSTER EU-WEST", value: "eu-west-k8s" },
  { label: "CLUSTER AP-SOUTH", value: "dev-local-minikube" },
  { label: "ALL CLUSTERS", value: "all" },
];

const SIDEBAR_STATE_KEY = "xenon_sidebar_collapsed";
const NAV_ITEMS = [
  { href: "dashboard.html", icon: "grid_view", label: "Overview", page: "overview", perm: null },
  { href: "servers.html", icon: "dns", label: "Servers & RDS", page: "servers", perm: "servers.view" },
  { href: "pipelines.html", icon: "rocket_launch", label: "Builds", page: "pipelines", perm: "pipelines.view" },
  { href: "traffic.html", icon: "shield", label: "WAF & CloudFront", page: "traffic", perm: "traffic.view" },
  { href: "codecommit.html", icon: "merge", label: "CodeCommit", page: "codecommit", perm: "codecommit.view" },
  { href: "workflows.html", icon: "groups", label: "Team Workflows", page: "workflows", perm: "workflows.view" },
  { href: "ai-doctor.html", icon: "smart_toy", label: "AI Bot", page: "ai-doctor", perm: "ai_doctor.view" },
  { href: "logs.html", icon: "terminal", label: "Logs & ELK", page: "logs", perm: "logs.view" },
  { href: "settings.html", icon: "tune", label: "Settings", page: "settings", perm: null },
];
const NAV_PERM_BY_HREF = {
  "servers.html": "servers.view",
  "pipelines.html": "pipelines.view",
  "traffic.html": "traffic.view",
  "codecommit.html": "codecommit.view",
  "workflows.html": "workflows.view",
  "ai-doctor.html": "ai_doctor.view",
  "logs.html": "logs.view",
};

function _syncUnifiedNav(activePage) {
  const nav = document.querySelector("aside#opSidebar nav");
  if (!nav) return;
  const currentFile = (window.location.pathname.split("/").pop() || "dashboard.html").toLowerCase();
  nav.innerHTML = NAV_ITEMS.map((item) => {
    const isAct = activePage === item.page || currentFile === item.href;
    const cls = isAct
      ? "flex items-center gap-2.5 px-3 py-2 rounded-lg bg-primary text-on-primary font-medium"
      : "flex items-center gap-2.5 px-3 py-2 rounded-lg text-text-secondary hover:bg-surface-container hover:text-text-primary transition-colors";
    return `<a ${isAct ? 'aria-current="page"' : ""} class="${cls}" href="${item.href}"><span class="material-symbols-outlined text-[18px]">${item.icon}</span><span>${item.label}</span></a>`;
  }).join("");
}

function _applyNavPermissions(user) {
  if (!user) return;
  const nav = document.querySelector("aside#opSidebar nav");
  if (!nav) return;
  Object.entries(NAV_PERM_BY_HREF).forEach(([href, permKey]) => {
    const link = nav.querySelector(`a[href="${href}"]`);
    if (link) {
      link.classList.toggle("hidden", !hasPermission(permKey));
    }
  });
}

export function getActiveEnv() {
  return sessionStorage.getItem("xenon_env") || sessionStorage.getItem("opspulse_env") || "Staging-UAT";
}

export function setActiveEnv(env) {
  sessionStorage.setItem("xenon_env", env);
}

export function getActiveCluster() {
  return sessionStorage.getItem("xenon_cluster") || sessionStorage.getItem("opspulse_cluster") || "all";
}

export function setActiveCluster(val) {
  sessionStorage.setItem("xenon_cluster", val);
}

export async function initShell({
  activePage = "overview",
  onEnvChange = null,
  onClusterChange = null,
  onSearch = null,
} = {}) {
  if (!requireAuth()) throw new Error("Not authenticated");

  document.body.classList.add("xn-has-sidebar");
  _applyPersistedSidebarState();

  bindAvatarFallbacks();
  _syncUnifiedNav(activePage);
  _syncUserHeader(getUser());
  _applyNavPermissions(getUser());
  _renderOwnerNavLink(getUser(), activePage);

  // Refresh user profile & permissions in background (never blocks initial render)
  if (isLoggedIn()) {
    api.getPoll("/api/auth/me")
      .then((u) => {
        if (u) {
          setUser(u);
          _syncUserHeader(u);
          _applyNavPermissions(u);
          _renderOwnerNavLink(u, activePage);
        }
      })
      .catch(() => {});
  }

  _wire3DSidebarToggle();
  _wireSidebarMobileDrawer();
  _wireClusterSwitcher(onClusterChange);
  _wireEnvSelector(onEnvChange);
  _wireGlobalSearch(onSearch);
  _wireNotifications();
  _wireUserMenu();
  _refreshSidebarPower();
}

function _applyPersistedSidebarState() {
  const collapsed = localStorage.getItem(SIDEBAR_STATE_KEY) === "1";
  document.body.classList.toggle("sidebar-collapsed", collapsed);
}

function _toggleSidebar3D() {
  if (window.innerWidth < 1024) {
    document.getElementById("opSidebar")?.classList.toggle("mobile-open");
    return;
  }
  const willCollapse = !document.body.classList.contains("sidebar-collapsed");
  document.body.classList.toggle("sidebar-collapsed", willCollapse);
  localStorage.setItem(SIDEBAR_STATE_KEY, willCollapse ? "1" : "0");
}

function _wire3DSidebarToggle() {
  // Ensure header toggle button exists even on pages without explicit markup
  let toggleBtn = document.getElementById("xnSidebarToggleBtn");
  const headerLeft = document.querySelector("header > div:first-child");
  if (!toggleBtn && headerLeft) {
    toggleBtn = document.createElement("button");
    toggleBtn.id = "xnSidebarToggleBtn";
    toggleBtn.type = "button";
    toggleBtn.title = "Toggle 3D Sidebar ([)";
    toggleBtn.setAttribute("aria-label", "Toggle Navigation Sidebar");
    toggleBtn.className = "hidden lg:inline-flex items-center justify-center w-8 h-8 rounded-lg border border-border bg-background hover:bg-surface-container text-text-primary cursor-pointer transition-colors";
    toggleBtn.innerHTML = `<span class="material-symbols-outlined xn-toggle-icon text-[18px]">menu_open</span>`;
    headerLeft.prepend(toggleBtn);
  }

  toggleBtn?.addEventListener("click", (e) => {
    e.stopPropagation();
    _toggleSidebar3D();
  });

  // Also inject a subtle 3D fold button inside the top logo bar of the sidebar
  const sidebarBrandRow = document.querySelector("aside#opSidebar a[href='index.html']");
  if (sidebarBrandRow && !document.getElementById("xnSidebarInnerFoldBtn")) {
    sidebarBrandRow.classList.add("justify-between");
    const leftGroup = document.createElement("div");
    leftGroup.className = "flex items-center gap-2";
    while (sidebarBrandRow.firstChild) leftGroup.appendChild(sidebarBrandRow.firstChild);
    sidebarBrandRow.appendChild(leftGroup);

    const foldBtn = document.createElement("button");
    foldBtn.id = "xnSidebarInnerFoldBtn";
    foldBtn.type = "button";
    foldBtn.title = "Fold Sidebar (3D)";
    foldBtn.className = "hidden lg:inline-flex w-6 h-6 items-center justify-center rounded border border-border bg-background hover:bg-surface-container text-text-secondary hover:text-text-primary cursor-pointer";
    foldBtn.innerHTML = `<span class="material-symbols-outlined text-[14px]">chevron_left</span>`;
    foldBtn.addEventListener("click", (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      _toggleSidebar3D();
    });
    sidebarBrandRow.appendChild(foldBtn);
  }

  // Keyboard shortcut `[` outside inputs
  document.addEventListener("keydown", (e) => {
    if (e.key === "[" && !["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement?.tagName)) {
      _toggleSidebar3D();
    }
  });
}

function _renderOwnerNavLink(user, activePage) {
  const nav = document.querySelector("aside#opSidebar nav");
  if (!nav) return;

  const existing = document.getElementById("xnOwnerNavLink");
  if (!user || user.role !== "owner") {
    if (existing) existing.remove();
    return;
  }

  const isActive = activePage === "owner";
  const cls = isActive
    ? "flex items-center justify-between px-3 py-2 rounded-lg bg-primary text-on-primary font-medium"
    : "flex items-center justify-between px-3 py-2 rounded-lg text-text-secondary hover:bg-surface-container hover:text-text-primary transition-colors";

  const el = existing || document.createElement("a");
  el.id = "xnOwnerNavLink";
  el.href = "owner.html";
  if (isActive) el.setAttribute("aria-current", "page");
  else el.removeAttribute("aria-current");
  el.className = cls;
  el.innerHTML = `
    <span class="flex items-center gap-2.5">
      <span class="material-symbols-outlined text-[18px]">admin_panel_settings</span>
      <span>Owner Portal</span>
    </span>
    <span class="font-mono-tech text-[9px] font-semibold uppercase px-1.5 py-0.5 rounded ${isActive ? "bg-secondary text-on-primary" : "bg-secondary/10 text-secondary"}">OWNER</span>
  `;
  if (!existing) {
    nav.appendChild(el);
  }
}

function _syncUserHeader(user) {
  if (!user) return;
  const name = user.display_name || user.username || "Alex Rivers";
  const roleDefaults = {
    owner: "Platform Owner",
    admin: "Staff DevOps",
    user: "Platform Engineer",
  };
  const title = user.title || roleDefaults[user.role] || "Platform Engineer";
  const initials = getInitials(name);

  document.querySelectorAll("[data-op-user-name]").forEach((el) => { el.textContent = name; });
  document.querySelectorAll("[data-op-user-title]").forEach((el) => { el.textContent = title; });
  document.querySelectorAll("[data-op-greeting-first]").forEach((el) => {
    el.textContent = name.split(" ")[0];
  });
  document.querySelectorAll("[data-op-user-initials]").forEach((el) => {
    el.textContent = initials;
  });
}

function _wireSidebarMobileDrawer() {
  const sidebar = document.getElementById("opSidebar");
  const openBtn = document.getElementById("opMobileMenuBtn");
  if (!sidebar || !openBtn) return;

  openBtn.addEventListener("click", (e) => {
    e.stopPropagation();
    sidebar.classList.toggle("mobile-open");
  });

  document.addEventListener("click", (e) => {
    if (
      sidebar.classList.contains("mobile-open") &&
      !sidebar.contains(e.target) &&
      !openBtn.contains(e.target)
    ) {
      sidebar.classList.remove("mobile-open");
    }
  });
}

function _wireClusterSwitcher(onClusterChange) {
  const btn = document.getElementById("opClusterBtn");
  const labelEl = document.getElementById("opClusterLabel");
  if (!btn || !labelEl) return;

  const currentVal = getActiveCluster();
  const initial = CLUSTERS.find((c) => c.value === currentVal) || CLUSTERS[0];
  labelEl.textContent = currentVal === "all" ? "CLUSTER AP-SOUTH" : initial.label;

  const container = btn.parentElement;
  container.classList.add("relative");

  const menu = document.createElement("div");
  menu.className = "op-popover left-0 right-0 top-full mt-1.5 p-1.5";
  menu.innerHTML = CLUSTERS.map((c) => `
    <button type="button" data-cluster-val="${escapeHtml(c.value)}"
      class="w-full text-left px-2.5 py-1.5 rounded-md font-mono-tech text-[11px] flex items-center justify-between hover:bg-surface-container transition-colors cursor-pointer ${c.value === currentVal ? "bg-background font-semibold text-text-primary" : "text-text-secondary"}">
      <span>${escapeHtml(c.label)}</span>
      ${c.value === currentVal ? '<span class="w-1.5 h-1.5 rounded-full bg-success"></span>' : ""}
    </button>
  `).join("");
  container.appendChild(menu);

  btn.addEventListener("click", (e) => {
    e.stopPropagation();
    menu.classList.toggle("active");
  });

  menu.addEventListener("click", (e) => {
    const item = e.target.closest("[data-cluster-val]");
    if (!item) return;
    const val = item.dataset.clusterVal;
    const found = CLUSTERS.find((c) => c.value === val);
    setActiveCluster(val);
    labelEl.textContent = found ? found.label : "CLUSTER AP-SOUTH";
    menu.classList.remove("active");
    showToast(`Switched cluster filter to ${found?.label || val}`, "info", 2200);
    if (typeof onClusterChange === "function") onClusterChange(val);
  });

  document.addEventListener("click", (e) => {
    if (!container.contains(e.target)) menu.classList.remove("active");
  });
}

function _wireEnvSelector(onEnvChange) {
  const sel = document.getElementById("opEnvSelect");
  if (!sel) return;
  sel.value = getActiveEnv();

  sel.addEventListener("change", () => {
    const val = sel.value;
    setActiveEnv(val);
    if (typeof onEnvChange === "function") onEnvChange(val);
  });
}

function _wireGlobalSearch(onSearch) {
  const input = document.getElementById("opGlobalSearch");
  if (!input) return;

  const wrapper = input.parentElement;
  wrapper.classList.add("relative");

  const pop = document.createElement("div");
  pop.className = "op-popover left-0 top-full mt-2 w-96 max-w-[90vw] p-2 max-h-80 overflow-y-auto";
  wrapper.appendChild(pop);

  const runSearch = debounce(async (val) => {
    const q = val.trim();
    if (typeof onSearch === "function") onSearch(q);
    if (!q) {
      pop.classList.remove("active");
      pop.innerHTML = "";
      return;
    }
    try {
      const data = await api.get(`/api/search?q=${encodeURIComponent(q)}`);
      const results = data?.results || [];
      if (!results.length) {
        pop.innerHTML = `<div class="px-3 py-3 text-[12px] text-text-muted font-mono-tech">No matching nodes, pipelines, or tickets for "${escapeHtml(q)}"</div>`;
      } else {
        pop.innerHTML = results.map((r) => `
          <a href="${escapeHtml(r.href)}" class="block px-3 py-2 rounded-lg hover:bg-background transition-colors">
            <div class="flex items-center justify-between gap-2">
              <span class="text-[12.5px] font-medium text-text-primary truncate">${escapeHtml(r.title)}</span>
              <span class="font-mono-tech text-[10px] uppercase px-1.5 py-0.5 rounded bg-surface-container text-text-secondary shrink-0">${escapeHtml(r.category)}</span>
            </div>
            <div class="text-[11px] text-text-muted truncate mt-0.5">${escapeHtml(r.subtitle)}</div>
          </a>
        `).join("");
      }
      pop.classList.add("active");
    } catch {
      pop.classList.remove("active");
    }
  }, 200);

  input.addEventListener("input", (e) => runSearch(e.target.value));
  input.addEventListener("focus", (e) => {
    if (e.target.value.trim()) pop.classList.add("active");
  });
  document.addEventListener("click", (e) => {
    if (!wrapper.contains(e.target)) pop.classList.remove("active");
  });
}

function _wireNotifications() {
  const btn = document.getElementById("opNotifBtn");
  const dot = document.getElementById("opNotifDot");
  if (!btn) return;

  const wrapper = document.createElement("div");
  wrapper.className = "relative flex items-center";
  btn.parentNode.insertBefore(wrapper, btn);
  wrapper.appendChild(btn);

  const pop = document.createElement("div");
  pop.className = "op-popover right-0 top-full mt-2 w-80 p-3";
  wrapper.appendChild(pop);

  async function loadNotifs() {
    try {
      const data = await api.getPoll("/api/settings/notifications");
      const notifs = data?.notifications || [];
      const unread = data?.unread_count || 0;
      if (dot) dot.style.display = unread > 0 ? "block" : "none";

      pop.innerHTML = `
        <div class="flex items-center justify-between pb-2 mb-2 border-b border-border-subtle">
          <span class="font-mono-tech text-[10.5px] uppercase tracking-wider text-text-muted">NOTIFICATIONS (${unread})</span>
          <button type="button" id="opMarkNotifRead" class="text-[11.5px] font-medium text-accent hover:underline cursor-pointer">Mark all read</button>
        </div>
        <div class="space-y-1.5 max-h-72 overflow-y-auto">
          ${notifs.length ? notifs.map((n) => `
            <a href="${escapeHtml(n.link || "dashboard.html")}" class="block p-2 rounded-lg hover:bg-background ${n.read ? "opacity-65" : "bg-background/70"}">
              <div class="flex items-center gap-1.5">
                <span class="w-1.5 h-1.5 rounded-full ${n.severity === "critical" ? "bg-secondary" : n.severity === "success" ? "bg-success" : "bg-accent"}"></span>
                <span class="text-[12px] font-semibold text-text-primary leading-snug">${escapeHtml(n.title)}</span>
              </div>
              <div class="text-[11.5px] text-text-secondary mt-0.5">${escapeHtml(n.detail)}</div>
              <div class="font-mono-tech text-[10px] text-text-muted mt-1">${relativeTime(n.created_at)}</div>
            </a>
          `).join("") : '<div class="py-4 text-center text-[12px] text-text-muted">All caught up</div>'}
        </div>
      `;

      pop.querySelector("#opMarkNotifRead")?.addEventListener("click", async () => {
        await api.post("/api/settings/notifications/read-all", {});
        await loadNotifs();
      });
    } catch { /* ignore */ }
  }

  loadNotifs();
  btn.addEventListener("click", async (e) => {
    e.stopPropagation();
    await loadNotifs();
    pop.classList.toggle("active");
  });
  document.addEventListener("click", (e) => {
    if (!wrapper.contains(e.target)) pop.classList.remove("active");
  });
}

function _wireUserMenu() {
  const trigger = document.getElementById("opUserMenuBtn");
  if (!trigger) return;

  trigger.classList.add("relative", "cursor-pointer");
  const pop = document.createElement("div");
  pop.className = "op-popover right-0 top-full mt-2 w-56 p-1.5";
  const u = getUser();
  const ownerRow = u?.role === "owner" ? `
    <a href="owner.html" class="flex items-center justify-between px-3 py-2 rounded-lg text-[12.5px] text-text-primary hover:bg-background font-medium">
      <span class="flex items-center gap-2"><span class="material-symbols-outlined text-[16px] text-secondary">admin_panel_settings</span><span>Owner Portal</span></span>
      <span class="font-mono-tech text-[9px] px-1.5 py-0.5 rounded bg-secondary/10 text-secondary">OWNER</span>
    </a>
  ` : "";

  pop.innerHTML = `
    ${ownerRow}
    <a href="settings.html?tab=team" class="flex items-center gap-2 px-3 py-2 rounded-lg text-[12.5px] text-text-primary hover:bg-background">
      <span class="material-symbols-outlined text-[16px] text-text-secondary">manage_accounts</span>
      <span>Team &amp; Password</span>
    </a>
    <a href="settings.html" class="flex items-center gap-2 px-3 py-2 rounded-lg text-[12.5px] text-text-primary hover:bg-background">
      <span class="material-symbols-outlined text-[16px] text-text-secondary">tune</span>
      <span>Workspace Settings</span>
    </a>
    <a href="docs.html" class="flex items-center gap-2 px-3 py-2 rounded-lg text-[12.5px] text-text-primary hover:bg-background">
      <span class="material-symbols-outlined text-[16px] text-text-secondary">menu_book</span>
      <span>Documentation</span>
    </a>
    <div class="my-1 border-t border-border-subtle"></div>
    <button type="button" id="opShellLogoutBtn" class="w-full flex items-center gap-2 px-3 py-2 rounded-lg text-[12.5px] text-secondary font-medium hover:bg-background cursor-pointer">
      <span class="material-symbols-outlined text-[16px]">logout</span>
      <span>Sign Out</span>
    </button>
  `;
  trigger.appendChild(pop);

  trigger.addEventListener("click", (e) => {
    e.stopPropagation();
    pop.classList.toggle("active");
  });
  document.addEventListener("click", (e) => {
    if (!trigger.contains(e.target)) pop.classList.remove("active");
  });

  pop.querySelector("#opShellLogoutBtn")?.addEventListener("click", async () => {
    pop.classList.remove("active");
    const ok = await showConfirm({
      title: "Sign Out",
      message: "Sign out of your Xenon session?",
      confirmText: "Sign Out",
      cancelText: "Stay",
      type: "danger",
    });
    if (ok) await logout();
  });
}

async function _refreshSidebarPower() {
  const el = document.getElementById("opSidebarPowerPct");
  if (!el) return;
  try {
    const s = await api.getPoll("/api/servers/summary");
    if (s && s.server_power_pct) el.textContent = `${s.server_power_pct}%`;
  } catch { /* ignore */ }
}
