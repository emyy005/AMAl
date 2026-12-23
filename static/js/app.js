(function () {
  window.showToast = function (message, isError) {
    let el = document.getElementById("apex-toast");
    if (!el) { el = document.createElement("div"); el.id = "apex-toast"; document.body.appendChild(el); }
    el.textContent = message;
    el.className = "toast show" + (isError ? " error" : "");
    clearTimeout(el._t);
    el._t = setTimeout(() => el.classList.remove("show"), 3600);
  };
  window.setApexTheme = function (mode) {
    const isLight = mode === "light";
    document.body.classList.toggle("light-theme", isLight);
    localStorage.setItem("apex_theme", isLight ? "light" : "dark");
    document.querySelectorAll("[data-theme-btn]").forEach(b => b.classList.toggle("active", b.getAttribute("data-theme-btn") === (isLight ? "light" : "dark")));
  };
  window.setApexCurrency = function (cur) {
    localStorage.setItem("apex_currency", cur);
    document.querySelectorAll("[data-currency-label]").forEach(el => el.textContent = cur);
    document.querySelectorAll("[data-currency-select]").forEach(el => el.value = cur);
  };
  window.setCookieConsent = function (choice) {
    localStorage.setItem("apex_cookie_consent", choice);
    const banner = document.getElementById("cookie-banner");
    if (banner) banner.classList.remove("show");
    fetch("/api/event", { method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({event_type: "privacy.cookie_consent", path: location.pathname, metadata: {choice}}) }).catch(() => {});
    window.showToast("Privacy preference saved: " + choice);
  };
  document.addEventListener("DOMContentLoaded", () => {
    window.setApexTheme(localStorage.getItem("apex_theme") || "dark");
    window.setApexCurrency(localStorage.getItem("apex_currency") || "USD");
    const openBtn = document.getElementById("menu-btn");
    const closeBtn = document.getElementById("drawer-close");
    const drawer = document.getElementById("apex-drawer");
    const backdrop = document.getElementById("drawer-backdrop");
    if (openBtn && drawer && backdrop) {
      openBtn.addEventListener("click", () => { drawer.classList.add("open"); backdrop.classList.add("open"); });
      if (closeBtn) closeBtn.addEventListener("click", () => { drawer.classList.remove("open"); backdrop.classList.remove("open"); });
      backdrop.addEventListener("click", () => { drawer.classList.remove("open"); backdrop.classList.remove("open"); });
    }
    document.querySelectorAll("[data-sub-toggle]").forEach(btn => {
      btn.addEventListener("click", () => {
        const t = document.getElementById(btn.getAttribute("data-sub-toggle"));
        if (t) t.classList.toggle("open");
      });
    });
    const search = document.getElementById("drawer-search");
    if (search) {
      search.addEventListener("input", () => {
        const q = search.value.toLowerCase().trim();
        document.querySelectorAll("[data-nav-item]").forEach(row => {
          row.style.display = !q || row.textContent.toLowerCase().includes(q) ? "" : "none";
        });
      });
    }
    const banner = document.getElementById("cookie-banner");
    if (banner && !localStorage.getItem("apex_cookie_consent")) banner.classList.add("show");
    const fab = document.getElementById("support-fab");
    const modal = document.getElementById("support-modal");
    if (fab && modal) fab.addEventListener("click", () => modal.classList.toggle("open"));
  });
})();
