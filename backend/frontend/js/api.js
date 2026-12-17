/**
 * Xenon API Client, Session Lifecycle & Shared UI Helpers
 * -------------------------------------------------------
 * Features:
 *   - Sliding refresh token capture (`X-Refreshed-Token` header)
 *   - Explicit `poll=1` background polling helper that skips sliding refresh
 *   - Client-side real mouse/keyboard inactivity timer (ignores polls)
 *   - Single-session `409 session_conflict` exception support for login modal
 *   - Role helpers (`isOwner`, `isAdmin`, `hasPermission`, `requireOwner`)
 */

const API_BASE = (
  window.XENON_CONFIG?.API_BASE_URL ||
  window.OPSPULSE_CONFIG?.API_BASE_URL ||
  window.CSR_CONFIG?.API_BASE_URL ||
  ""
).replace(/\/$/, "");

const TOKEN_KEY = "csr_token";
const USER_KEY = "csr_user";
const INACTIVITY_LIMIT_MS = (window.XENON_CONFIG?.INACTIVITY_MINUTES || 20) * 60 * 1000;

let _lastRealActivityMs = Date.now();
let _inactivityTimerStarted = false;

export function escapeHtml(value) {
  if (value === null || value === undefined) return "";
  return String(value)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

export function getToken()    { return localStorage.getItem(TOKEN_KEY); }
export function setToken(t)   { localStorage.setItem(TOKEN_KEY, t); }
export function removeToken() { localStorage.removeItem(TOKEN_KEY); }

export function getUser()     { try { return JSON.parse(localStorage.getItem(USER_KEY)); } catch { return null; } }
export function setUser(u)    { localStorage.setItem(USER_KEY, JSON.stringify(u)); }
export function removeUser()  { localStorage.removeItem(USER_KEY); }

export function isLoggedIn()  { return !!getToken(); }
export function isOwner()     { return getUser()?.role === "owner"; }
export function isAdmin()     { const r = getUser()?.role; return r === "owner" || r === "admin"; }

export function hasPermission(key) {
  const u = getUser();
  if (!u) return false;
  if (u.role === "owner") return true;
  if (key === "owner.portal") return false;
  if (u.permissions && key in u.permissions) return !!u.permissions[key];
  return u.role === "admin";
}

export function requireAuth() {
  if (!isLoggedIn()) {
    window.location.href = "/login.html";
    return false;
  }
  startInactivityMonitor();
  return true;
}

export function requireAdmin() {
  if (!isLoggedIn()) { window.location.href = "/login.html"; return false; }
  if (!isAdmin())    { window.location.href = "/dashboard.html"; return false; }
  return true;
}

export function requireOwner() {
  if (!isLoggedIn()) { window.location.href = "/login.html"; return false; }
  if (!isOwner())    { window.location.href = "/dashboard.html"; return false; }
  return true;
}

// Client-side real mouse/keyboard inactivity enforcement (ignores background polling)
export function startInactivityMonitor() {
  if (_inactivityTimerStarted || typeof window === "undefined") return;
  _inactivityTimerStarted = true;
  _lastRealActivityMs = Date.now();

  const bump = () => { _lastRealActivityMs = Date.now(); };
  ["mousemove", "mousedown", "keydown", "touchstart", "scroll"].forEach((evt) => {
    window.addEventListener(evt, bump, { passive: true });
  });

  setInterval(async () => {
    if (!isLoggedIn()) return;
    if (Date.now() - _lastRealActivityMs >= INACTIVITY_LIMIT_MS) {
      try { await api.post("/api/auth/logout", {}); } catch { /* ignore */ }
      removeToken();
      removeUser();
      window.location.href = "/login.html?reason=idle";
    }
  }, 30_000);
}

async function request(method, path, body) {
  const headers = {};
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const token = getToken();
  if (token) headers["Authorization"] = `Bearer ${token}`;

  const opts = { method, headers };
  if (body !== undefined) opts.body = JSON.stringify(body);

  let res;
  try {
    res = await fetch(`${API_BASE}${path}`, opts);
  } catch {
    throw new Error("Network error — cannot reach the Xenon API");
  }

  // Sliding session renewal on active non-polling requests
  const refreshed = res.headers.get("X-Refreshed-Token");
  if (refreshed) setToken(refreshed);

  if (res.status === 401) {
    const authReason = res.headers.get("X-Auth-Reason") || "expired";
    removeToken();
    removeUser();
    const isAuthEndpoint = path.startsWith("/api/auth/login") || path.startsWith("/api/auth/demo-session");
    const pathname = typeof window !== "undefined" ? window.location.pathname : "";
    const isPublicPage = pathname.endsWith("/login.html") || pathname.endsWith("/index.html") || pathname === "/";
    if (!isAuthEndpoint && !isPublicPage) {
      window.location.href = `/login.html?reason=${encodeURIComponent(authReason)}`;
      return;
    }
  }

  const contentType = res.headers.get("content-type") || "";
  if (contentType.includes("text/csv") || contentType.includes("text/plain") || contentType.includes("text/markdown")) {
    const text = await res.text();
    if (!res.ok) throw new Error(text || `HTTP ${res.status}`);
    return text;
  }

  const data = await res.json().catch(() => ({}));
  if (refreshed && data && typeof data === "object" && data.refreshed_token) {
    setToken(data.refreshed_token);
  }

  if (!res.ok) {
    const msg = data.detail || data.message || `HTTP ${res.status}`;
    const err = new Error(typeof msg === "string" ? msg : JSON.stringify(msg));
    err.status = res.status;
    err.code = data.code || null;
    err.payload = data;
    throw err;
  }
  return data;
}

export const api = {
  get:     (path)       => request("GET", path),
  getPoll: (path)       => request("GET", path + (path.includes("?") ? "&poll=1" : "?poll=1")),
  post:    (path, body) => request("POST", path, body),
  put:     (path, body) => request("PUT", path, body),
  patch:   (path, body) => request("PATCH", path, body),
  delete:  (path)       => request("DELETE", path),
};

export async function login(username, password, force = false) {
  const data = await api.post("/api/auth/login", { username, password, force });
  setToken(data.access_token);
  setUser(data.user);
  _lastRealActivityMs = Date.now();
  return data.user;
}

export async function startDemoSession(role = "owner") {
  const data = await api.post("/api/auth/demo-session", { role });
  setToken(data.access_token);
  setUser(data.user);
  _lastRealActivityMs = Date.now();
  return data.user;
}

export async function logout() {
  try { await api.post("/api/auth/logout", {}); } catch { /* ignore */ }
  removeToken();
  removeUser();
  window.location.href = "/login.html";
}

// ─── Toast System ───────────────────────────────────────────────

let toastContainer = null;

function ensureToastContainer() {
  if (!toastContainer) {
    toastContainer = document.createElement("div");
    toastContainer.className = "op-toast-container";
    document.body.appendChild(toastContainer);
  }
  return toastContainer;
}

export function showToast(message, type = "info", duration = 3800) {
  const icons = { success: "check_circle", error: "error", warning: "warning", info: "info" };
  const colors = { success: "#0f7a36", error: "#c8153d", warning: "#d97706", info: "#2563eb" };
  const container = ensureToastContainer();
  const toast = document.createElement("div");
  toast.className = `op-toast op-toast-${type}`;

  const iconEl = document.createElement("span");
  iconEl.className = "material-symbols-outlined text-[18px]";
  iconEl.style.color = colors[type] || colors.info;
  iconEl.textContent = icons[type] || "info";

  const msgEl = document.createElement("span");
  msgEl.textContent = message;

  toast.appendChild(iconEl);
  toast.appendChild(msgEl);
  container.appendChild(toast);

  setTimeout(() => {
    toast.style.animation = "opToastOut 0.2s ease forwards";
    setTimeout(() => toast.remove(), 220);
  }, duration);
}

// ─── Confirm Modal ──────────────────────────────────────────────

export function showConfirm({
  title = "Confirm Action",
  message = "Are you sure you want to proceed?",
  confirmText = "Confirm",
  cancelText = "Cancel",
  type = "danger",
} = {}) {
  return new Promise((resolve) => {
    const existing = document.getElementById("opConfirmOverlay");
    if (existing) existing.remove();

    const overlay = document.createElement("div");
    overlay.id = "opConfirmOverlay";
    overlay.className = "op-modal-overlay active";
    overlay.style.zIndex = "3000";

    const okCls =
      type === "danger"
        ? "bg-secondary hover:opacity-90 text-on-primary"
        : "bg-primary hover:bg-primary-hover text-on-primary";

    overlay.innerHTML = `
      <div class="op-modal max-w-md p-6">
        <div class="font-mono-tech text-[10.5px] uppercase tracking-wider text-text-muted mb-1">CONFIRM ACTION</div>
        <h3 class="font-display text-[19px] font-semibold text-text-primary mb-2">${escapeHtml(title)}</h3>
        <p class="text-[13.5px] text-text-secondary leading-relaxed mb-6">${escapeHtml(message)}</p>
        <div class="flex items-center justify-end gap-2.5">
          <button id="opConfirmCancelBtn" class="px-4 py-2 rounded-lg bg-surface hover:bg-surface-container border border-border text-[13px] font-medium text-text-primary cursor-pointer">${escapeHtml(cancelText)}</button>
          <button id="opConfirmOkBtn" class="px-4 py-2 rounded-lg ${okCls} text-[13px] font-medium cursor-pointer">${escapeHtml(confirmText)}</button>
        </div>
      </div>
    `;

    document.body.appendChild(overlay);
    const cleanup = (result) => { overlay.remove(); resolve(result); };
    overlay.querySelector("#opConfirmOkBtn").addEventListener("click", () => cleanup(true));
    overlay.querySelector("#opConfirmCancelBtn").addEventListener("click", () => cleanup(false));
    overlay.addEventListener("click", (e) => { if (e.target === overlay) cleanup(false); });
  });
}

export function openModal(id) {
  const el = typeof id === "string" ? document.getElementById(id) : id;
  if (el) el.classList.add("active");
}

export function closeModal(id) {
  const el = typeof id === "string" ? document.getElementById(id) : id;
  if (el) el.classList.remove("active");
}

export function formatDate(iso) {
  if (!iso) return "—";
  try {
    return new Intl.DateTimeFormat("en-IN", {
      dateStyle: "medium",
      timeStyle: "short",
      timeZone: "Asia/Kolkata",
    }).format(new Date(iso));
  } catch {
    return String(iso);
  }
}

export function timeUntil(iso) {
  if (!iso) return "No TTL";
  const diff = new Date(iso).getTime() - Date.now();
  if (Number.isNaN(diff) || diff <= 0) return "Expired";
  const totalMin = Math.floor(diff / 60000);
  const h = Math.floor(totalMin / 60);
  const m = totalMin % 60;
  return `${String(h).padStart(2, "0")}h ${String(m).padStart(2, "0")}m`;
}

export function relativeTime(iso) {
  if (!iso) return "just now";
  const diffSec = Math.max(1, Math.floor((Date.now() - new Date(iso).getTime()) / 1000));
  if (diffSec < 60) return `${diffSec}s ago`;
  const m = Math.floor(diffSec / 60);
  if (m < 60) return `${m}m ago`;
  const h = Math.floor(m / 60);
  if (h < 24) return `${h}h ago`;
  return `${Math.floor(h / 24)}d ago`;
}

export function downloadText(filename, content, mime = "text/plain") {
  const blob = new Blob([content], { type: mime });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function debounce(fn, delay = 240) {
  let timer = null;
  return (...args) => {
    clearTimeout(timer);
    timer = setTimeout(() => fn(...args), delay);
  };
}

export function getInitials(name = "XN") {
  const parts = String(name || "XN").trim().split(/\s+/);
  if (parts.length >= 2) return (parts[0][0] + parts[1][0]).toUpperCase();
  return String(name || "XN").slice(0, 2).toUpperCase();
}

export function bindAvatarFallbacks(root = document) {
  root.querySelectorAll("img[data-avatar-fallback]").forEach((img) => {
    if (img.dataset.boundFallback) return;
    img.dataset.boundFallback = "1";
    const replaceWithBadge = () => {
      if (!img.isConnected) return;
      const initials = img.dataset.avatarFallback || "XN";
      const badge = document.createElement("div");
      badge.className = img.className + " flex items-center justify-center bg-primary text-on-primary font-mono-tech text-[11px] font-semibold shrink-0";
      badge.textContent = initials;
      img.replaceWith(badge);
    };
    if (img.complete && img.naturalWidth === 0) {
      replaceWithBadge();
      return;
    }
    img.addEventListener("error", replaceWithBadge);
  });
}
