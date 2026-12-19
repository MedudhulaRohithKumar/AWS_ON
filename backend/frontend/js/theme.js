/**
 * Xenon Global Theme Engine (Light / Dark)
 * - Runs synchronously in <head> so there is ZERO white/dark flash on load.
 * - Persists user preference in localStorage under "xenon_theme".
 * - Auto-mounts a sleek Sun/Moon toggle button in the top header of every page.
 */
(function () {
  var KEY = "xenon_theme";

  function getPreferred() {
    try {
      var saved = localStorage.getItem(KEY);
      if (saved === "dark" || saved === "light") return saved;
    } catch (e) {}
    return window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches
      ? "dark"
      : "light";
  }

  function applyTheme(mode) {
    var isDark = mode === "dark";
    document.documentElement.classList.toggle("dark", isDark);
    document.documentElement.setAttribute("data-theme", mode);
    updateButtons(isDark);
  }

  function updateButtons(isDark) {
    document.querySelectorAll("[data-theme-toggle]").forEach(function (btn) {
      btn.setAttribute("aria-label", isDark ? "Switch to light theme" : "Switch to dark theme");
      btn.setAttribute("title", isDark ? "Switch to Light Mode" : "Switch to Dark Mode");
      var icon = btn.querySelector(".xn-theme-icon");
      if (icon) icon.textContent = isDark ? "light_mode" : "dark_mode";
    });
  }

  function toggleTheme() {
    var next = document.documentElement.classList.contains("dark") ? "light" : "dark";
    try { localStorage.setItem(KEY, next); } catch (e) {}
    applyTheme(next);
  }

  function createToggleBtn() {
    var btn = document.createElement("button");
    btn.type = "button";
    btn.setAttribute("data-theme-toggle", "1");
    btn.className = "xn-theme-toggle inline-flex items-center justify-center w-8 h-8 rounded-lg border border-border bg-background hover:bg-surface-container text-text-primary cursor-pointer transition-colors shrink-0";
    var isDark = document.documentElement.classList.contains("dark");
    btn.innerHTML = '<span class="material-symbols-outlined xn-theme-icon text-[18px]">' + (isDark ? "light_mode" : "dark_mode") + "</span>";
    btn.addEventListener("click", toggleTheme);
    return btn;
  }

  function mountToggle() {
    if (document.querySelector("[data-theme-toggle]")) {
      document.querySelectorAll("[data-theme-toggle]").forEach(function (b) {
        if (!b.dataset.xnBound) {
          b.dataset.xnBound = "1";
          b.addEventListener("click", toggleTheme);
        }
      });
      updateButtons(document.documentElement.classList.contains("dark"));
      return;
    }

    // Dashboard pages: place right next to notification bell
    var notifBtn = document.getElementById("opNotifBtn");
    if (notifBtn && notifBtn.parentElement) {
      var target = notifBtn.parentElement.parentElement;
      if (target && target.classList.contains("flex")) {
        target.insertBefore(createToggleBtn(), notifBtn.parentElement);
        return;
      }
    }

    // Landing / Login / Docs pages: right side of header
    var header = document.querySelector("header");
    if (header) {
      var rightRow = header.querySelector("div > div:last-child");
      if (rightRow && rightRow.classList.contains("flex")) {
        rightRow.prepend(createToggleBtn());
      }
    }
  }

  // Apply IMMEDIATELY before paint
  applyTheme(getPreferred());

  window.xenonToggleTheme = toggleTheme;
  window.xenonSetTheme = function (mode) {
    try { localStorage.setItem(KEY, mode); } catch (e) {}
    applyTheme(mode);
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", function () {
      mountToggle();
      // Re-run once after shell.js mounts notification popover wrapper
      setTimeout(mountToggle, 350);
    });
  } else {
    mountToggle();
    setTimeout(mountToggle, 350);
  }
})();
