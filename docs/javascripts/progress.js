// Reading progress: remembers finished chapters in localStorage (never leaves the browser),
// ticks them off in the navigation and shows the reader's loyalty tier on the story map.
(() => {
  const KEY = "pgdorm.shifts.v1";
  const TIERS = [
    [20, "MATRIARCH", "🏆"],
    [12, "GOLD", "🥇"],
    [4, "SILVER", "🥈"],
    [0, "CALF", "🐣"],
  ];

  const load = () => {
    try {
      return new Set(JSON.parse(localStorage.getItem(KEY) || "[]"));
    } catch {
      return new Set();
    }
  };
  const save = (set) => {
    try {
      localStorage.setItem(KEY, JSON.stringify([...set]));
    } catch {
      /* private mode: progress simply isn't remembered */
    }
  };
  const norm = (href) => new URL(href, location.href).pathname.replace(/index\.html$/, "");

  const decorateNav = (read) => {
    document.querySelectorAll(".md-nav__link[href]").forEach((a) => {
      a.classList.toggle("dorm-read", read.has(norm(a.href)));
    });
  };

  const renderProgress = (read) => {
    document.querySelectorAll(".dorm-progress").forEach((el) => {
      const total = Number(el.dataset.chapters || 20);
      const done = Math.min(read.size, total);
      const [, tier, badge] = TIERS.find(([min]) => done >= min);
      const pct = Math.round((done / total) * 100);
      el.innerHTML =
        `<strong>${badge} ${done}/${total} shifts</strong>` +
        `<span class="dorm-progress__bar" role="progressbar" aria-label="Reading progress" ` +
        `aria-valuemin="0" aria-valuemax="${total}" aria-valuenow="${done}">` +
        `<span style="width:${pct}%"></span></span>` +
        `<span>Loyalty tier: <strong>${tier}</strong></span>`;
    });
  };

  const watchChapter = (read) => {
    if (!document.querySelector(".dorm-hero")) return;
    const here = norm(location.href);
    const sentinel = document.querySelector(".dorm-pager") || document.querySelector("article > :last-child");
    if (!sentinel || read.has(here)) return;
    const io = new IntersectionObserver((entries) => {
      if (entries.some((e) => e.isIntersecting)) {
        read.add(here);
        save(read);
        decorateNav(read);
        io.disconnect();
      }
    });
    io.observe(sentinel);
  };

  const init = () => {
    const read = load();
    decorateNav(read);
    renderProgress(read);
    watchChapter(read);
  };

  if (typeof document$ !== "undefined") {
    document$.subscribe(init);
  } else {
    document.addEventListener("DOMContentLoaded", init);
  }
})();
