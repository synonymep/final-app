document.addEventListener("DOMContentLoaded", () => {
  const body = document.body;
  const themeButtons = Array.from(document.querySelectorAll("[data-theme-toggle]"));
  const themeIconTargets = Array.from(document.querySelectorAll("[data-theme-icon]"));
  const themeLabelTargets = Array.from(document.querySelectorAll("[data-theme-label]"));
  const themeStateTargets = Array.from(document.querySelectorAll("[data-theme-state]"));
  const storageKey = "lc-ultra-theme";
  const collapseKey = "lc-ultra-sidebar-collapsed";
  const prefersDark = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;

  const setTheme = (theme, persist = true) => {
    body.classList.remove("theme-light", "theme-dark");
    body.classList.add(theme === "dark" ? "theme-dark" : "theme-light");
    body.dataset.theme = theme;
    themeIconTargets.forEach((node) => { node.textContent = theme === "dark" ? "☀" : "☾"; });
    themeLabelTargets.forEach((node) => { node.textContent = theme === "dark" ? "Mode clair" : "Mode sombre"; });
    themeStateTargets.forEach((node) => { node.textContent = theme === "dark" ? "Sombre" : "Clair"; });
    themeButtons.forEach((button) => {
      button.setAttribute("aria-label", theme === "dark" ? "Passer en mode clair" : "Passer en mode sombre");
    });
    if (persist) {
      localStorage.setItem(storageKey, theme);
    }
  };

  const savedTheme = localStorage.getItem(storageKey);
  setTheme(savedTheme || (prefersDark ? "dark" : "light"), false);

  themeButtons.forEach((button) => {
    button.addEventListener("click", () => {
      const next = body.classList.contains("theme-dark") ? "light" : "dark";
      setTheme(next, true);
    });
  });

  const liveDate = document.querySelector("[data-live-date]");
  const liveTime = document.querySelector("[data-live-time]");
  const updateClock = () => {
    if (!liveDate && !liveTime) return;
    const now = new Date();
    if (liveDate) {
      liveDate.textContent = now.toLocaleDateString("fr-MA", {
        weekday: "short",
        day: "2-digit",
        month: "short"
      });
    }
    if (liveTime) {
      liveTime.textContent = now.toLocaleTimeString("fr-MA", {
        hour: "2-digit",
        minute: "2-digit"
      });
    }
  };
  updateClock();
  window.setInterval(updateClock, 30000);

  const searchInput = document.getElementById("global-search-input");
  document.addEventListener("keydown", (event) => {
    const tag = document.activeElement ? document.activeElement.tagName : "";
    const isTypingField = /INPUT|TEXTAREA|SELECT/.test(tag);
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
      if (searchInput) {
        event.preventDefault();
        searchInput.focus();
        searchInput.select();
      }
    }
    if (!isTypingField && event.key === "/" && searchInput) {
      event.preventDefault();
      searchInput.focus();
    }
  });

  const navToggle = document.getElementById("nav-toggle");
  const collapseTargets = Array.from(document.querySelectorAll("[data-shell-toggle]"));
  const applyCollapseState = (collapsed) => {
    body.classList.toggle("sidebar-collapsed", collapsed && window.innerWidth > 1180);
    collapseTargets.forEach((button) => {
      button.setAttribute(
        "aria-label",
        body.classList.contains("sidebar-collapsed") ? "Déployer le menu latéral" : "Réduire le menu latéral"
      );
    });
  };

  const savedCollapse = localStorage.getItem(collapseKey) === "1";
  applyCollapseState(savedCollapse);

  collapseTargets.forEach((button) => {
    button.addEventListener("click", () => {
      if (window.innerWidth <= 1180 && navToggle) {
        navToggle.checked = !navToggle.checked;
        return;
      }
      const next = !body.classList.contains("sidebar-collapsed");
      localStorage.setItem(collapseKey, next ? "1" : "0");
      applyCollapseState(next);
    });
  });

  // Drawer closes on navigation, escape and when switching to desktop.
  if (navToggle) {
    document.querySelectorAll(".sidebar a").forEach((link) => {
      link.addEventListener("click", () => { navToggle.checked = false; });
    });
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape") navToggle.checked = false;
    });
  }

  window.addEventListener("resize", () => {
    if (navToggle && window.innerWidth > 920) navToggle.checked = false;
    applyCollapseState(localStorage.getItem(collapseKey) === "1");
  });

  const scrollTopButton = document.querySelector("[data-scroll-top]");
  const updateScrollButton = () => {
    if (!scrollTopButton) return;
    scrollTopButton.classList.toggle("is-visible", window.scrollY > 260);
  };
  updateScrollButton();
  window.addEventListener("scroll", updateScrollButton, { passive: true });
  scrollTopButton?.addEventListener("click", () => {
    window.scrollTo({ top: 0, behavior: "smooth" });
  });

  let index = 0;
  document.querySelectorAll(".content-shell > *, .auth-page > .card, .search-result-item, .entity-nav").forEach((node) => {
    if (!node.style.getPropertyValue("--reveal-delay")) {
      node.style.setProperty("--reveal-delay", `${Math.min(index, 18) * 40}ms`);
      index += 1;
    }
  });
});
