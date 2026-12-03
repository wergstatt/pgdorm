// Interactive benchmark charts: Metric (Duration / Instructions / Round-Trips),
// Latency (0 ms / 1 ms / 10 ms), live fastest-first sorting, 3-part shading, and hover tooltips.
(() => {
  const STORE_KEY = "pgdorm.bench.view.v1";
  const SVG_NS = "http://www.w3.org/2000/svg";
  const TONE_COLORS = {
    pgdorm: ["var(--dorm-d-primary,#3b4bdb)", "0.85"],
    fast: ["var(--dorm-d-ok,#0c8f78)", "0.85"],
    peer: ["var(--dorm-d-muted,#5d6579)", "0.65"],
  };

  const fmtMs = (ms) => {
    if (ms <= 0) return "0 ms";
    if (ms < 0.1) return `${ms.toFixed(3)} ms`;
    if (ms < 10) return `${ms.toFixed(2)} ms`;
    if (ms < 100) return `${ms.toFixed(1)} ms`;
    return `${Math.round(ms).toLocaleString("en-US")} ms`;
  };

  const fmtInstr = (n) => {
    if (n >= 1e9) return `${(n / 1e9).toFixed(2)}B`;
    if (n >= 1e6) return `${(n / 1e6).toFixed(1)}M`;
    if (n >= 1e3) return `${(n / 1e3).toFixed(1)}k`;
    return `${Math.round(n)}`;
  };

  const fmtRatio = (a, b) => {
    if (!b || b <= 0) return "1.0×";
    const r = a / b;
    return r >= 10 ? `${r.toFixed(0)}×` : `${r.toFixed(1)}×`;
  };

  const loadState = () => {
    try {
      const s = JSON.parse(localStorage.getItem(STORE_KEY) || "{}");
      const metric = ["duration", "instructions", "rtts"].includes(s.metric)
        ? s.metric
        : "duration";
      const latency = [0, 1, 10].includes(Number(s.latency)) ? Number(s.latency) : 1;
      return { metric, latency };
    } catch {
      return { metric: "duration", latency: 1 };
    }
  };

  const saveState = (st) => {
    try {
      localStorage.setItem(STORE_KEY, JSON.stringify(st));
    } catch {
      /* ignore private browsing */
    }
  };

  const computeRow = (e, state) => {
    if (state.metric === "duration") {
      const c = e.cpu_ms;
      const s = e.server_ms;
      const n = e.rtts * state.latency;
      const tot = c + s + n;
      return {
        ...e,
        total: tot,
        client: c,
        server: s,
        network: n,
        valText: fmtMs(tot),
        tipTitle: `${e.label} · ${fmtMs(tot)}`,
        tipDetail: `Client ${fmtMs(c)} · Server ${fmtMs(s)} · Network ${fmtMs(n)} (${e.rtts} RTT)`,
      };
    }
    if (state.metric === "instructions") {
      const c = e.client_instr;
      const s = e.server_instr;
      const tot = c + s;
      return {
        ...e,
        total: tot,
        client: c,
        server: s,
        network: 0,
        valText: `${fmtInstr(tot)} instr`,
        tipTitle: `${e.label} · ${fmtInstr(tot)} instr`,
        tipDetail: `Client ${fmtInstr(c)} · PG Server ${fmtInstr(s)}`,
      };
    }
    const r = e.rtts;
    return {
      ...e,
      total: r,
      client: r,
      server: 0,
      network: 0,
      valText: `${r} RTT${r === 1 ? "" : "s"}`,
      tipTitle: `${e.label} · ${r} RTT${r === 1 ? "" : "s"}`,
      tipDetail: `${r} network turnaround${r === 1 ? "" : "s"}`,
    };
  };

  const fmtTick = (v, metric) => {
    if (v <= 0) return "0";
    if (metric === "duration") return fmtMs(v);
    if (metric === "instructions") return fmtInstr(v);
    return Number.isInteger(v) ? `${v}` : v.toFixed(1);
  };

  const esc = (s) =>
    String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");

  const patternsSvg = (prefix) => {
    const out = [];
    for (const [k, [color, op]] of Object.entries(TONE_COLORS)) {
      out.push(
        `<pattern id="${prefix}-hatch-${k}" patternUnits="userSpaceOnUse" width="6" height="6" patternTransform="rotate(45)">` +
          `<rect width="6" height="6" fill="${color}" fill-opacity="0.16"/>` +
          `<line x1="0" y1="0" x2="0" y2="6" stroke="${color}" stroke-width="2" stroke-opacity="${op}"/>` +
          `</pattern>`,
        `<pattern id="${prefix}-dots-${k}" patternUnits="userSpaceOnUse" width="6" height="6">` +
          `<rect width="6" height="6" fill="${color}" fill-opacity="0.10"/>` +
          `<circle cx="2" cy="2" r="1.15" fill="${color}" fill-opacity="0.62"/>` +
          `<circle cx="5" cy="5" r="1.15" fill="${color}" fill-opacity="0.62"/>` +
          `</pattern>`
      );
    }
    return out.join("");
  };

  const barSegmentsSvg = (x, y, totalW, barH, row, prefix, clipId, defs) => {
    const tkey = row.tone === "fast" || row.tone === "pgdorm" ? row.tone : "peer";
    if ((row.server <= 0 && row.network <= 0) || row.total <= 0) {
      return `<rect x="${x}" y="${y}" width="${totalW.toFixed(1)}" height="${barH}" rx="4" class="b-${tkey}"/>`;
    }
    const cw = totalW * (row.client / row.total);
    const sw = totalW * (row.server / row.total);
    const nw = Math.max(0, totalW - cw - sw);
    defs.push(`<clipPath id="${clipId}"><rect x="${x}" y="${y}" width="${totalW.toFixed(1)}" height="${barH}" rx="4"/></clipPath>`);
    const parts = [`<g clip-path="url(#${clipId})">`];
    let cur = x;
    if (cw > 0) {
      parts.push(`<rect x="${cur.toFixed(1)}" y="${y}" width="${cw.toFixed(1)}" height="${barH}" class="b-${tkey}"/>`);
      cur += cw;
    }
    if (sw > 0) {
      if (cur > x + 1) parts.push(`<line x1="${cur.toFixed(1)}" y1="${y}" x2="${cur.toFixed(1)}" y2="${y + barH}" class="b-div"/>`);
      parts.push(`<rect x="${cur.toFixed(1)}" y="${y}" width="${sw.toFixed(1)}" height="${barH}" fill="url(#${prefix}-hatch-${tkey})"/>`);
      cur += sw;
    }
    if (nw > 0) {
      if (cur > x + 1) parts.push(`<line x1="${cur.toFixed(1)}" y1="${y}" x2="${cur.toFixed(1)}" y2="${y + barH}" class="b-div"/>`);
      parts.push(`<rect x="${cur.toFixed(1)}" y="${y}" width="${nw.toFixed(1)}" height="${barH}" fill="url(#${prefix}-dots-${tkey})"/>`);
    }
    parts.push("</g>");
    return parts.join("");
  };

  const axisSvg = (x, w, y, maxV, metric) =>
    `<text x="${x}" y="${y}" class="b-axis">0</text>` +
    `<text x="${(x + w / 2).toFixed(1)}" y="${y}" text-anchor="middle" class="b-axis">${esc(fmtTick(maxV / 2, metric))}</text>` +
    `<text x="${(x + w).toFixed(1)}" y="${y}" text-anchor="end" class="b-axis">${esc(fmtTick(maxV, metric))}</text>`;

  const lblCls = (t) => (t === "fast" ? "b-lbl-ok" : t === "pgdorm" ? "b-lbl-b" : "b-lbl");

  const modeSubtitle = (spec, state) => {
    if (state.metric === "duration") {
      const latLbl = state.latency === 0 ? "Localhost · 0 ms" : state.latency === 1 ? "One-Zone · 1 ms/RTT" : "Remote · 10 ms/RTT";
      return `${spec.subtitle} · Duration (${latLbl})`;
    }
    if (state.metric === "instructions") return `${spec.subtitle} · Hardware Instructions (Client + PG)`;
    return `${spec.subtitle} · Wire Round-Trips (lower is better)`;
  };

  const renderSingle = (spec, state) => {
    const rows = spec.rows.map((e) => computeRow(e, state)).sort((a, b) => a.total - b.total);
    const w = 760, top = 72, rowH = 30, barH = 18, barX = 166, barW = 566;
    const h = top + rows.length * rowH + 46;
    const maxV = Math.max(...rows.map((r) => r.total), 0.001);
    const defs = [patternsSvg(spec.id_prefix)];
    const body = [
      `<rect width="${w}" height="${h}" class="b-bg"/>`,
      `<text x="20" y="28" class="b-h">${esc(spec.title)}</text>`,
      `<text x="20" y="48" class="b-s">${esc(modeSubtitle(spec, state))}</text>`,
      `<line x1="20" y1="60" x2="${w - 20}" y2="60" class="b-line"/>`,
    ];
    rows.forEach((r, idx) => {
      const y = top + idx * rowH;
      const midY = (y + barH / 2 + 4).toFixed(1);
      const fillW = Math.max(5, (r.total / maxV) * barW);
      body.push(
        `<g class="b-row" role="img" tabindex="0" data-tip-title="${esc(r.tipTitle)}" data-tip-detail="${esc(r.tipDetail)}" aria-label="${esc(r.tipTitle + " — " + r.tipDetail)}">` +
          `<text x="${barX - 10}" y="${midY}" text-anchor="end" class="${lblCls(r.tone)}">${esc(r.label)}</text>` +
          `<rect x="${barX}" y="${y}" width="${barW}" height="${barH}" rx="4" class="b-track"/>` +
          barSegmentsSvg(barX, y, fillW, barH, r, spec.id_prefix, `${spec.id_prefix}-clip-${idx}`, defs) +
          `</g>`
      );
    });
    body.push(axisSvg(barX, barW, top + rows.length * rowH + 10, maxV, state.metric));
    body.push(`<text x="20" y="${h - 10}" class="b-s">Hover or focus any bar for exact numbers · lower is better</text>`);
    return { svg: wrapSvg(w, h, spec.title, defs, body), rows };
  };

  const renderDual = (spec, state) => {
    const lRows = spec.left.map((e) => computeRow(e, state));
    const rRows = spec.right.map((e) => computeRow(e, state));
    const lMap = Object.fromEntries(lRows.map((r) => [r.label, r]));
    const rMap = Object.fromEntries(rRows.map((r) => [r.label, r]));
    const labels = Object.keys(lMap).sort(
      (a, b) => lMap[a].total + rMap[a].total - (lMap[b].total + rMap[b].total)
    );
    const w = 760, top = 92, rowH = 30, barH = 18, lx = 136, lw = 286, rx = 446, rw = 286;
    const h = top + labels.length * rowH + 46;
    const maxL = Math.max(...lRows.map((r) => r.total), 0.001);
    const maxR = Math.max(...rRows.map((r) => r.total), 0.001);
    const defs = [patternsSvg(spec.id_prefix)];
    const body = [
      `<rect width="${w}" height="${h}" class="b-bg"/>`,
      `<text x="20" y="28" class="b-h">${esc(spec.title)}</text>`,
      `<text x="20" y="48" class="b-s">${esc(modeSubtitle(spec, state))}</text>`,
      `<line x1="20" y1="60" x2="${w - 20}" y2="60" class="b-line"/>`,
      `<text x="${lx}" y="79" class="b-sh">${esc(spec.left_heading)}</text>`,
      `<text x="${rx}" y="79" class="b-sh">${esc(spec.right_heading)}</text>`,
    ];
    labels.forEach((lbl, idx) => {
      const y = top + idx * rowH;
      const midY = (y + barH / 2 + 4).toFixed(1);
      const lr = lMap[lbl], rr = rMap[lbl];
      body.push(`<text x="${lx - 10}" y="${midY}" text-anchor="end" class="${lblCls(lr.tone)}">${esc(lbl)}</text>`);
      for (const [px, pw, row, maxV, side, tag] of [
        [lx, lw, lr, maxL, "l", "Export"],
        [rx, rw, rr, maxR, "r", "Ingest"],
      ]) {
        const fillW = Math.max(5, (row.total / maxV) * pw);
        const tt = `${tag} · ${row.tipTitle}`;
        body.push(
          `<g class="b-row" role="img" tabindex="0" data-tip-title="${esc(tt)}" data-tip-detail="${esc(row.tipDetail)}" aria-label="${esc(tt + " — " + row.tipDetail)}">` +
            `<rect x="${px}" y="${y}" width="${pw}" height="${barH}" rx="4" class="b-track"/>` +
            barSegmentsSvg(px, y, fillW, barH, row, spec.id_prefix, `${spec.id_prefix}-clip-${side}-${idx}`, defs) +
            `</g>`
        );
      }
    });
    const ay = top + labels.length * rowH + 10;
    body.push(axisSvg(lx, lw, ay, maxL, state.metric));
    body.push(axisSvg(rx, rw, ay, maxR, state.metric));
    body.push(`<text x="20" y="${h - 10}" class="b-s">Hover or focus any bar for exact numbers · lower is better</text>`);
    return { svg: wrapSvg(w, h, spec.title, defs, body), left: lRows, right: rRows };
  };

  const wrapSvg = (w, h, title, defs, body) =>
    `<svg xmlns="${SVG_NS}" class="dorm-diagram" viewBox="0 0 ${w} ${h}" role="img" aria-label="${esc(title)}">` +
    `<title>${esc(title)}</title>` +
    `<style>` +
    `.b-bg{fill:var(--dorm-d-bg,#fff)}.b-track{fill:var(--dorm-d-panel,#f4f2ec)}` +
    `.b-line{stroke:var(--dorm-d-line,#e7e3da);stroke-width:1}` +
    `.b-div{stroke:var(--dorm-d-bg,#fff);stroke-width:1.2;stroke-opacity:0.9}` +
    `.b-pgdorm{fill:var(--dorm-d-primary,#3b4bdb)}.b-fast{fill:var(--dorm-d-ok,#0c8f78)}` +
    `.b-peer{fill:var(--dorm-d-muted,#5d6579);fill-opacity:0.58}` +
    `.b-row{cursor:pointer}.b-row:hover .b-track,.b-row:focus .b-track{stroke:var(--dorm-primary,#3b4bdb);stroke-width:1.2}` +
    `.b-h{font:750 15px Geist,system-ui,sans-serif;fill:var(--dorm-d-ink,#10131f)}` +
    `.b-s{font:500 11.5px Geist,system-ui,sans-serif;fill:var(--dorm-d-muted,#5d6579)}` +
    `.b-sh{font:700 12px Geist,system-ui,sans-serif;fill:var(--dorm-d-ink,#10131f)}` +
    `.b-lbl{font:500 12px Geist,system-ui,sans-serif;fill:var(--dorm-d-ink,#10131f)}` +
    `.b-lbl-b{font:700 12px Geist,system-ui,sans-serif;fill:var(--dorm-d-primary,#3b4bdb)}` +
    `.b-lbl-ok{font:700 12px Geist,system-ui,sans-serif;fill:var(--dorm-d-ok,#0c8f78)}` +
    `.b-axis{font:500 10px "JetBrains Mono",ui-monospace,monospace;fill:var(--dorm-d-muted,#5d6579)}` +
    `</style><defs>${defs.join("")}</defs>${body.join("")}</svg>`;

  const updatePill = (sc, rendered, state) => {
    const pill = document.querySelector(`[data-bench-pill="${sc}"]`);
    if (!pill) return;
    let pg, bestPeer;
    if (rendered.left) {
      const sumBy = (arr) => Object.fromEntries(arr.map((r) => [r.label, r.total]));
      const lm = sumBy(rendered.left), rm = sumBy(rendered.right);
      const totals = rendered.left.map((r) => ({ ...r, total: lm[r.label] + rm[r.label] }));
      pg = totals.find((r) => r.is_primary);
      bestPeer = totals.filter((r) => !r.is_pgdorm).sort((a, b) => a.total - b.total)[0];
    } else {
      pg = rendered.rows.find((r) => r.is_primary);
      bestPeer = rendered.rows.filter((r) => !r.is_pgdorm).sort((a, b) => a.total - b.total)[0];
    }
    if (!pg || !bestPeer) return;
    const pgVal = state.metric === "duration" ? fmtMs(pg.total) : state.metric === "instructions" ? fmtInstr(pg.total) : `${pg.total} RTT${pg.total === 1 ? "" : "s"}`;
    const verb = state.metric === "duration" ? "faster" : state.metric === "instructions" ? "less instr" : "fewer RTTs";
    if (pg.total <= bestPeer.total) {
      pill.className = "dorm-pill dorm-pill--ok";
      pill.textContent =
        pg.total === bestPeer.total
          ? `Tie · ${pgVal}`
          : `pgdorm ${fmtRatio(bestPeer.total, pg.total)} ${verb} · ${pgVal}`;
    } else {
      pill.className = "dorm-pill dorm-pill--warn";
      pill.textContent = `${bestPeer.label} ${fmtRatio(pg.total, bestPeer.total)} ${verb} · pgdorm ${pgVal}`;
    }
  };

  const bindTooltips = (root, tip) => {
    const show = (row, ev) => {
      const title = row.getAttribute("data-tip-title");
      const detail = row.getAttribute("data-tip-detail");
      if (!title) return;
      tip.innerHTML = `<strong>${esc(title)}</strong><span>${esc(detail || "")}</span>`;
      tip.hidden = false;
      const rect = row.getBoundingClientRect();
      const x = ev && ev.clientX ? ev.clientX : rect.left + rect.width * 0.5;
      const y = rect.top - 10;
      const tw = tip.offsetWidth || 220;
      const left = Math.max(8, Math.min(window.innerWidth - tw - 8, x - tw / 2));
      const top = Math.max(8, y - tip.offsetHeight);
      tip.style.left = `${left}px`;
      tip.style.top = `${top}px`;
    };
    const hide = () => {
      tip.hidden = true;
    };
    root.querySelectorAll(".b-row").forEach((row) => {
      row.addEventListener("mouseenter", (ev) => show(row, ev));
      row.addEventListener("mousemove", (ev) => show(row, ev));
      row.addEventListener("focus", () => show(row, null));
      row.addEventListener("mouseleave", hide);
      row.addEventListener("blur", hide);
    });
  };

  const syncToolbar = (state) => {
    document.querySelectorAll("[data-bench-metric]").forEach((btn) => {
      btn.setAttribute("aria-checked", String(btn.dataset.benchMetric === state.metric));
    });
    const latGroup = document.querySelector(".dorm-bbar__lat");
    const latEnabled = state.metric === "duration";
    if (latGroup) latGroup.classList.toggle("is-disabled", !latEnabled);
    document.querySelectorAll("[data-bench-latency]").forEach((btn) => {
      btn.setAttribute("aria-checked", String(Number(btn.dataset.benchLatency) === state.latency));
      btn.disabled = !latEnabled;
    });
    const showSrv = state.metric === "duration" || state.metric === "instructions";
    const showNet = state.metric === "duration" && state.latency > 0;
    const legS = document.querySelector('[data-leg="server"]');
    const legN = document.querySelector('[data-leg="network"]');
    const legC = document.querySelector('[data-leg="client"]');
    if (legC) legC.lastChild.textContent = state.metric === "rtts" ? "Wire RTTs" : "Client";
    if (legS) legS.hidden = !showSrv;
    if (legN) legN.hidden = !showNet;
  };

  const init = () => {
    const dataEl = document.getElementById("dorm-bench-data");
    const tip = document.getElementById("dorm-btip");
    if (!dataEl || !tip) return;
    const data = JSON.parse(dataEl.textContent || "{}");
    const state = loadState();

    const renderAll = () => {
      syncToolbar(state);
      tip.hidden = true;
      document.querySelectorAll(".dorm-bchart[data-bench-scenario]").forEach((box) => {
        const sc = box.dataset.benchScenario;
        const spec = data[sc];
        if (!spec) return;
        const rendered = spec.kind === "dual" ? renderDual(spec, state) : renderSingle(spec, state);
        box.innerHTML = rendered.svg;
        bindTooltips(box, tip);
        updatePill(sc, rendered, state);
      });
    };

    document.querySelectorAll("[data-bench-metric]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.metric = btn.dataset.benchMetric;
        saveState(state);
        renderAll();
      });
    });
    document.querySelectorAll("[data-bench-latency]").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (btn.disabled) return;
        state.latency = Number(btn.dataset.benchLatency);
        saveState(state);
        renderAll();
      });
    });
    renderAll();
  };

  if (typeof document$ !== "undefined") {
    document$.subscribe(init);
  } else {
    document.addEventListener("DOMContentLoaded", init);
  }
})();
