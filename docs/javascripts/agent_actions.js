// Progressive enhancement for the zero-JS Markdown page action menu (`partials/actions.html`).
(() => {
  const closeAll = (except) => {
    document.querySelectorAll("details.dorm-md-menu[open]").forEach((menu) => {
      if (menu !== except) menu.removeAttribute("open");
    });
  };

  let globalsBound = false;
  const bindGlobals = () => {
    if (globalsBound) return;
    globalsBound = true;
    document.addEventListener("click", (event) => {
      const target = event.target;
      const openMenu = target instanceof Element ? target.closest("details.dorm-md-menu") : null;
      closeAll(openMenu);
    });
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape") closeAll(null);
    });
  };

  const bindMenu = (menu) => {
    if (menu.dataset.dormBound === "1") return;
    menu.dataset.dormBound = "1";

    const copyBtn = menu.querySelector(".dorm-md-menu__copy");
    const status = menu.querySelector(".dorm-md-menu__status");
    if (!copyBtn || !navigator.clipboard || typeof navigator.clipboard.writeText !== "function") {
      return;
    }

    copyBtn.hidden = false;
    const label = copyBtn.querySelector(".dorm-md-menu__label");
    const defaultLabel = label ? label.textContent : "Copy page as Markdown";
    let resetTimer = 0;

    copyBtn.addEventListener("click", async () => {
      const url = copyBtn.dataset.mdUrl;
      if (!url) return;
      try {
        const response = await fetch(url, { headers: { Accept: "text/markdown, text/plain" } });
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const text = await response.text();
        await navigator.clipboard.writeText(text);
        if (label) label.textContent = "Copied .md ✓";
        if (status) status.textContent = "Copied page Markdown to clipboard.";
        clearTimeout(resetTimer);
        resetTimer = window.setTimeout(() => {
          if (label) label.textContent = defaultLabel;
          menu.removeAttribute("open");
        }, 1400);
      } catch {
        window.location.href = url;
      }
    });
  };

  const init = () => {
    bindGlobals();
    document.querySelectorAll("details.dorm-md-menu").forEach(bindMenu);
  };

  if (typeof document$ !== "undefined") {
    document$.subscribe(init);
  } else {
    document.addEventListener("DOMContentLoaded", init);
  }
})();
