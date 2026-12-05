// Reading progress: remembers finished chapters per track in localStorage (never leaves the
// browser), ticks them off in the navigation, and shows the reader's tier on each story map.
(() => {
  const TRACKS = {
    story: {
      key: "pgdorm.shifts.v1",
      noun: "chapters",
      tierLabel: "Loyalty tier",
      tiers: [
        [30, "MATRIARCH", "🏆"],
        [18, "GOLD", "🥇"],
        [6, "SILVER", "🥈"],
        [0, "CALF", "🐣"],
      ],
    },
    renovations: {
      key: "pgdorm.renovations.v1",
      noun: "renovations",
      tierLabel: "Crew rank",
      tiers: [
        [9, "MASTER BUILDER", "🏛️"],
        [6, "ARCHITECT", "📐"],
        [3, "FOREMAN", "👷"],
        [0, "APPRENTICE", "🔨"],
      ],
    },
  };

  const load = (key) => {
    try {
      return new Set(JSON.parse(localStorage.getItem(key) || "[]"));
    } catch {
      return new Set();
    }
  };
  const save = (key, set) => {
    try {
      localStorage.setItem(key, JSON.stringify([...set]));
    } catch {
      /* private mode: progress simply isn't remembered */
    }
  };
  const norm = (href) => new URL(href, location.href).pathname.replace(/index\.html$/, "");

  const decorateNav = (allRead) => {
    document.querySelectorAll(".md-nav__link[href]").forEach((a) => {
      a.classList.toggle("dorm-read", allRead.has(norm(a.href)));
    });
  };

  const renderProgress = (reads) => {
    document.querySelectorAll(".dorm-progress").forEach((el) => {
      const trackName = el.dataset.track || "story";
      const cfg = TRACKS[trackName] || TRACKS.story;
      const read = reads[trackName] || new Set();
      const total = Number(el.dataset.chapters || 30);
      const done = Math.min(read.size, total);
      const [, tier, badge] = cfg.tiers.find(([min]) => done >= min);
      const pct = Math.round((done / total) * 100);
      el.innerHTML =
        `<strong>${badge} ${done}/${total} ${cfg.noun}</strong>` +
        `<span class="dorm-progress__bar" role="progressbar" aria-label="Reading progress" ` +
        `aria-valuemin="0" aria-valuemax="${total}" aria-valuenow="${done}">` +
        `<span style="width:${pct}%"></span></span>` +
        `<span>${cfg.tierLabel}: <strong>${tier}</strong></span>`;
    });
  };

  const watchChapter = (reads, allRead) => {
    if (!document.querySelector(".dorm-hero")) return;
    const here = norm(location.href);
    const trackName = here.includes("/migrations/") ? "renovations" : "story";
    const cfg = TRACKS[trackName];
    const read = reads[trackName];
    const sentinel =
      document.querySelector(".dorm-pager") || document.querySelector("article > :last-child");
    if (!sentinel || read.has(here)) return;
    const io = new IntersectionObserver((entries) => {
      if (entries.some((e) => e.isIntersecting)) {
        read.add(here);
        allRead.add(here);
        save(cfg.key, read);
        decorateNav(allRead);
        io.disconnect();
      }
    });
    io.observe(sentinel);
  };

  const init = () => {
    const reads = {
      story: load(TRACKS.story.key),
      renovations: load(TRACKS.renovations.key),
    };
    const allRead = new Set([...reads.story, ...reads.renovations]);
    decorateNav(allRead);
    renderProgress(reads);
    watchChapter(reads, allRead);
  };

  if (typeof document$ !== "undefined") {
    document$.subscribe(init);
  } else {
    document.addEventListener("DOMContentLoaded", init);
  }
})();
