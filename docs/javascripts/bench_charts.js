// Interactive benchmark charts: sequential Metric -> Scale (Normalized/Raw) -> Latency controls,
// highlighted 100 baseline + nice vertical gridlines, PG% bar labels, and hover tooltips.
(() => {
  const STORE_KEY = "pgdorm.bench.view.v2";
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

  const fmtIdx = (v) => {
    if (v <= 0) return "0";
    if (v < 10) return v.toFixed(1);
    return `${Math.round(v).toLocaleString("en-US")}`;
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
      const scale = ["normalized", "raw"].includes(s.scale) ? s.scale : "normalized";
      const latency = [0, 1, 10].includes(Number(s.latency)) ? Number(s.latency) : 1;
      return { metric, scale, latency };
    } catch {
      return { metric: "duration", scale: "normalized", latency: 1 };
    }
  };

  const saveState = (st) => {
    try {
      localStorage.setItem(STORE_KEY, JSON.stringify(st));
    } catch {
      /* ignore private browsing */
    }
  };

  const isNorm = (state) => state.metric !== "rtts" && state.scale === "normalized";

  const computeBase = (entries, state) => {
    const primary = entries.find((e) => e.is_primary) || entries[0];
    if (!primary) return 1;
    if (state.metric === "duration") {
      // Always normalize Duration to pgdorm's Client + PG Server = 100 (excluding network).
      return Math.max(primary.cpu_ms + primary.server_ms, 1e-6);
    }
    if (state.metric === "instructions") {
      return Math.max(primary.client_instr + primary.server_instr, 1);
    }
    return 1;
  };

  const computeRow = (e, state, base) => {
    const norm = isNorm(state);
    const scaleVal = (v) => (norm ? (v / base) * 100 : v);
    if (state.metric === "duration") {
      const c = e.cpu_ms;
      const s = e.server_ms;
      const n = e.rtts * state.latency;
      const tot = c + s + n;
      const pgPct = tot > 0 ? Math.round((s / tot) * 100) : 0;
      const dispTot = scaleVal(tot);
      const valText = norm ? fmtIdx(dispTot) : fmtMs(tot);
      const titleSuffix = norm ? `${fmtIdx(dispTot)} (${fmtMs(tot)})` : fmtMs(tot);
      return {
        ...e,
        rawTotal: tot,
        total: dispTot,
        client: scaleVal(c),
        server: scaleVal(s),
        network: scaleVal(n),
        pgPct,
        valText,
        tipTitle: `${e.label} · ${titleSuffix}`,
        tipDetail: `Client ${fmtMs(c)} · PG ${fmtMs(s)} (${pgPct}%) · Net ${fmtMs(n)} (${e.rtts} RTT)`,
      };
    }
    if (state.metric === "instructions") {
      const c = e.client_instr;
      const s = e.server_instr;
      const tot = c + s;
      const pgPct = tot > 0 ? Math.round((s / tot) * 100) : 0;
      const dispTot = scaleVal(tot);
      const valText = norm ? fmtIdx(dispTot) : `${fmtInstr(tot)} instr`;
      const titleSuffix = norm ? `${fmtIdx(dispTot)} (${fmtInstr(tot)} instr)` : `${fmtInstr(tot)} instr`;
      return {
        ...e,
        rawTotal: tot,
        total: dispTot,
        client: scaleVal(c),
        server: scaleVal(s),
        network: 0,
        pgPct,
        valText,
        tipTitle: `${e.label} · ${titleSuffix}`,
        tipDetail: `Client ${fmtInstr(c)} · PG Server ${fmtInstr(s)} (${pgPct}%)`,
      };
    }
    const r = e.rtts;
    return {
      ...e,
      rawTotal: r,
      total: r,
      client: r,
      server: 0,
      network: 0,
      pgPct: 0,
      valText: `${r} RTT${r === 1 ? "" : "s"}`,
      tipTitle: `${e.label} · ${r} RTT${r === 1 ? "" : "s"}`,
      tipDetail: `${r} network turnaround${r === 1 ? "" : "s"}`,
    };
  };

  const niceTicks = (maxV, state, targetCount) => {
    const safeMax = Math.max(maxV, 1e-6);
    if (isNorm(state)) {
      const candidates = [25, 50, 100, 200, 250, 500, 1000, 2000, 2500, 5000, 10000, 20000];
      const step = candidates.find((s) => safeMax / s <= targetCount) || Math.ceil(safeMax / targetCount / 1000) * 1000;
      const axisMax = Math.max(step, Math.ceil(safeMax / step) * step);
      const ticks = [0];
      for (let v = step; v <= axisMax + 1e-6; v += step) ticks.push(Math.round(v));
      if (100 < axisMax && !ticks.includes(100)) {
        ticks.push(100);
        ticks.sort((a, b) => a - b);
      }
      return { axisMax, ticks };
    }
    if (state.metric === "rtts") {
      const rawStep = safeMax / targetCount;
      const step = rawStep <= 1 ? 1 : rawStep <= 2 ? 2 : rawStep <= 5 ? 5 : Math.ceil(rawStep / 5) * 5;
      const axisMax = Math.max(step, Math.ceil(safeMax / step) * step);
      const ticks = [];
      for (let v = 0; v <= axisMax; v += step) ticks.push(v);
      return { axisMax, ticks };
    }
    const rawStep = safeMax / targetCount;
    const pow = Math.pow(10, Math.floor(Math.log10(rawStep)));
    const normStep = rawStep / pow;
    const mult = normStep <= 1 ? 1 : normStep <= 2 ? 2 : normStep <= 2.5 ? 2.5 : normStep <= 5 ? 5 : 10;
    const step = mult * pow;
    const axisMax = Math.ceil(safeMax / step) * step;
    const ticks = [];
    for (let v = 0; v <= axisMax + step * 1e-4; v += step) ticks.push(v);
    return { axisMax, ticks };
  };

  const fmtTick = (v, state) => {
    if (v <= 0) return "0";
    if (isNorm(state)) return fmtIdx(v);
    if (state.metric === "duration") return fmtMs(v);
    if (state.metric === "instructions") return fmtInstr(v);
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

  const gridAndAxisSvg = (x, w, yTop, yBot, axisMax, ticks, state) => {
    const norm = isNorm(state);
    const out = [];
    let lastLabelX = -1e9;
    ticks.forEach((v, idx) => {
      const tx = x + (v / axisMax) * w;
      const isBase = norm && Math.abs(v - 100) < 1e-6;
      if (v > 0) {
        const cls = isBase ? "b-grid-base" : "b-grid";
        out.push(`<line x1="${tx.toFixed(1)}" y1="${yTop}" x2="${tx.toFixed(1)}" y2="${yBot}" class="${cls}"/>`);
      }
      const isLast = idx === ticks.length - 1;
      const anchor = v === 0 ? "start" : isLast ? "end" : "middle";
      const minGap = isBase ? 18 : 34;
      if (v === 0 || isLast || isBase || tx - lastLabelX >= minGap) {
        const cls = isBase ? "b-axis-base" : "b-axis";
        out.push(`<text x="${tx.toFixed(1)}" y="${yBot + 14}" text-anchor="${anchor}" class="${cls}">${esc(fmtTick(v, state))}</text>`);
        lastLabelX = tx;
      }
    });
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
    let pgMidX = null;
    if (sw > 0) {
      if (cur > x + 1) parts.push(`<line x1="${cur.toFixed(1)}" y1="${y}" x2="${cur.toFixed(1)}" y2="${y + barH}" class="b-div"/>`);
      parts.push(`<rect x="${cur.toFixed(1)}" y="${y}" width="${sw.toFixed(1)}" height="${barH}" fill="url(#${prefix}-hatch-${tkey})"/>`);
      if (sw >= 34 && row.pgPct > 0) pgMidX = cur + sw / 2;
      cur += sw;
    }
    if (nw > 0) {
      if (cur > x + 1) parts.push(`<line x1="${cur.toFixed(1)}" y1="${y}" x2="${cur.toFixed(1)}" y2="${y + barH}" class="b-div"/>`);
      parts.push(`<rect x="${cur.toFixed(1)}" y="${y}" width="${nw.toFixed(1)}" height="${barH}" fill="url(#${prefix}-dots-${tkey})"/>`);
    }
    parts.push("</g>");
    if (pgMidX !== null) {
      parts.push(
        `<text x="${pgMidX.toFixed(1)}" y="${(y + barH / 2 + 3.5).toFixed(1)}" text-anchor="middle" class="b-pgpct">${row.pgPct}%</text>`
      );
    }
    return parts.join("");
  };

  const lblCls = (t) => (t === "fast" ? "b-lbl-ok" : t === "pgdorm" ? "b-lbl-b" : "b-lbl");

  const modeSubtitle = (spec, state) => {
    const norm = isNorm(state);
    if (state.metric === "duration") {
      const latLbl = state.latency === 0 ? "Localhost · 0 ms" : state.latency === 1 ? "One-Zone · 1 ms/RTT" : "Remote · 10 ms/RTT";
      return norm
        ? `${spec.subtitle} · Normalized Duration (pgdorm py+PG = 100 · ${latLbl})`
        : `${spec.subtitle} · Duration (${latLbl})`;
    }
    if (state.metric === "instructions") {
      return norm
        ? `${spec.subtitle} · Normalized Instructions (pgdorm = 100)`
        : `${spec.subtitle} · Hardware Instructions (Client + PG)`;
    }
    return `${spec.subtitle} · Wire Round-Trips (lower is better)`;
  };

  const renderSingle = (spec, state) => {
    const base = computeBase(spec.rows, state);
    const rows = spec.rows.map((e) => computeRow(e, state, base)).sort((a, b) => a.total - b.total);
    const w = 760, top = 72, rowH = 30, barH = 18, barX = 166, barW = 566;
    const yBot = top + rows.length * rowH - 6;
    const h = top + rows.length * rowH + 46;
    const rawMax = Math.max(...rows.map((r) => r.total), 0.001);
    const { axisMax, ticks } = niceTicks(rawMax, state, 5);
    const defs = [patternsSvg(spec.id_prefix)];
    const body = [
      `<rect width="${w}" height="${h}" class="b-bg"/>`,
      `<text x="20" y="28" class="b-h">${esc(spec.title)}</text>`,
      `<text x="20" y="48" class="b-s">${esc(modeSubtitle(spec, state))}</text>`,
      `<line x1="20" y1="60" x2="${w - 20}" y2="60" class="b-line"/>`,
      gridAndAxisSvg(barX, barW, top - 4, yBot, axisMax, ticks, state),
    ];
    rows.forEach((r, idx) => {
      const y = top + idx * rowH;
      const midY = (y + barH / 2 + 4).toFixed(1);
      const fillW = Math.max(5, (r.total / axisMax) * barW);
      body.push(
        `<g class="b-row" role="img" tabindex="0" data-tip-title="${esc(r.tipTitle)}" data-tip-detail="${esc(r.tipDetail)}" aria-label="${esc(r.tipTitle + " — " + r.tipDetail)}">` +
          `<text x="${barX - 10}" y="${midY}" text-anchor="end" class="${lblCls(r.tone)}">${esc(r.label)}</text>` +
          `<rect x="${barX}" y="${y}" width="${barW}" height="${barH}" rx="4" class="b-track"/>` +
          barSegmentsSvg(barX, y, fillW, barH, r, spec.id_prefix, `${spec.id_prefix}-clip-${idx}`, defs) +
          `</g>`
      );
    });
    const footNote = isNorm(state)
      ? "Dashed blue line = 100 (pgdorm baseline) · % inside hatched segment = PG Server share · lower is better"
      : "Hover or focus any bar for exact numbers · % inside hatched segment = PG Server share · lower is better";
    body.push(`<text x="20" y="${h - 10}" class="b-s">${footNote}</text>`);
    return { svg: wrapSvg(w, h, spec.title, defs, body), rows };
  };

  const renderDual = (spec, state) => {
    const baseL = computeBase(spec.left, state);
    const baseR = computeBase(spec.right, state);
    const lRows = spec.left.map((e) => computeRow(e, state, baseL));
    const rRows = spec.right.map((e) => computeRow(e, state, baseR));
    const lMap = Object.fromEntries(lRows.map((r) => [r.label, r]));
    const rMap = Object.fromEntries(rRows.map((r) => [r.label, r]));
    const labels = Object.keys(lMap).sort(
      (a, b) => lMap[a].rawTotal + rMap[a].rawTotal - (lMap[b].rawTotal + rMap[b].rawTotal)
    );
    const w = 760, top = 92, rowH = 30, barH = 18, lx = 136, lw = 286, rx = 446, rw = 286;
    const yBot = top + labels.length * rowH - 6;
    const h = top + labels.length * rowH + 46;
    const gl = niceTicks(Math.max(...lRows.map((r) => r.total), 0.001), state, 4);
    const gr = niceTicks(Math.max(...rRows.map((r) => r.total), 0.001), state, 4);
    const defs = [patternsSvg(spec.id_prefix)];
    const body = [
      `<rect width="${w}" height="${h}" class="b-bg"/>`,
      `<text x="20" y="28" class="b-h">${esc(spec.title)}</text>`,
      `<text x="20" y="48" class="b-s">${esc(modeSubtitle(spec, state))}</text>`,
      `<line x1="20" y1="60" x2="${w - 20}" y2="60" class="b-line"/>`,
      `<text x="${lx}" y="79" class="b-sh">${esc(spec.left_heading)}</text>`,
      `<text x="${rx}" y="79" class="b-sh">${esc(spec.right_heading)}</text>`,
      gridAndAxisSvg(lx, lw, top - 4, yBot, gl.axisMax, gl.ticks, state),
      gridAndAxisSvg(rx, rw, top - 4, yBot, gr.axisMax, gr.ticks, state),
    ];
    labels.forEach((lbl, idx) => {
      const y = top + idx * rowH;
      const midY = (y + barH / 2 + 4).toFixed(1);
      const lr = lMap[lbl], rr = rMap[lbl];
      body.push(`<text x="${lx - 10}" y="${midY}" text-anchor="end" class="${lblCls(lr.tone)}">${esc(lbl)}</text>`);
      for (const [px, pw, row, axisMax, side, tag] of [
        [lx, lw, lr, gl.axisMax, "l", "Export"],
        [rx, rw, rr, gr.axisMax, "r", "Ingest"],
      ]) {
        const fillW = Math.max(5, (row.total / axisMax) * pw);
        const tt = `${tag} · ${row.tipTitle}`;
        body.push(
          `<g class="b-row" role="img" tabindex="0" data-tip-title="${esc(tt)}" data-tip-detail="${esc(row.tipDetail)}" aria-label="${esc(tt + " — " + row.tipDetail)}">` +
            `<rect x="${px}" y="${y}" width="${pw}" height="${barH}" rx="4" class="b-track"/>` +
            barSegmentsSvg(px, y, fillW, barH, row, spec.id_prefix, `${spec.id_prefix}-clip-${side}-${idx}`, defs) +
            `</g>`
        );
      }
    });
    body.push(`<text x="20" y="${h - 10}" class="b-s">Hover or focus any bar for exact numbers · lower is better</text>`);
    return { svg: wrapSvg(w, h, spec.title, defs, body), left: lRows, right: rRows };
  };

  const wrapSvg = (w, h, title, defs, body) =>
    `<svg xmlns="${SVG_NS}" class="dorm-diagram" viewBox="0 0 ${w} ${h}" role="img" aria-label="${esc(title)}">` +
    `<title>${esc(title)}</title>` +
    `<style>` +
    `.b-bg{fill:var(--dorm-d-bg,#fff)}.b-track{fill:var(--dorm-d-panel,#f4f2ec);fill-opacity:0.55}` +
    `.b-line{stroke:var(--dorm-d-line,#e7e3da);stroke-width:1}` +
    `.b-grid{stroke:var(--dorm-d-line,#d8d3c8);stroke-width:1;stroke-dasharray:2 3}` +
    `.b-grid-base{stroke:var(--dorm-d-primary,#3b4bdb);stroke-width:1.4;stroke-dasharray:3 2;stroke-opacity:0.85}` +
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
    `.b-axis-base{font:700 10px "JetBrains Mono",ui-monospace,monospace;fill:var(--dorm-d-primary,#3b4bdb)}` +
    `.b-pgpct{font:700 10px "JetBrains Mono",ui-monospace,monospace;fill:var(--dorm-d-ink,#10131f);` +
    `paint-order:stroke;stroke:var(--dorm-d-bg,#fff);stroke-width:3.5px;stroke-linejoin:round;pointer-events:none}` +
    `</style><defs>${defs.join("")}</defs>${body.join("")}</svg>`;

  const updatePill = (sc, rendered, state) => {
    const pill = document.querySelector(`[data-bench-pill="${sc}"]`);
    if (!pill) return;
    let pg, bestPeer;
    if (rendered.left) {
      const sumBy = (arr) => Object.fromEntries(arr.map((r) => [r.label, r.rawTotal]));
      const lm = sumBy(rendered.left), rm = sumBy(rendered.right);
      const totals = rendered.left.map((r) => ({ ...r, rawTotal: lm[r.label] + rm[r.label] }));
      pg = totals.find((r) => r.is_primary);
      bestPeer = totals.filter((r) => !r.is_pgdorm).sort((a, b) => a.rawTotal - b.rawTotal)[0];
    } else {
      pg = rendered.rows.find((r) => r.is_primary);
      bestPeer = rendered.rows.filter((r) => !r.is_pgdorm).sort((a, b) => a.rawTotal - b.rawTotal)[0];
    }
    if (!pg || !bestPeer) return;
    const pgVal = state.metric === "duration" ? fmtMs(pg.rawTotal) : state.metric === "instructions" ? fmtInstr(pg.rawTotal) : `${pg.rawTotal} RTT${pg.rawTotal === 1 ? "" : "s"}`;
    const verb = state.metric === "duration" ? "faster" : state.metric === "instructions" ? "less instr" : "fewer RTTs";
    if (pg.rawTotal <= bestPeer.rawTotal) {
      pill.className = "dorm-pill dorm-pill--ok";
      pill.textContent =
        pg.rawTotal === bestPeer.rawTotal
          ? `Tie · ${pgVal}`
          : `pgdorm ${fmtRatio(bestPeer.rawTotal, pg.rawTotal)} ${verb} · ${pgVal}`;
    } else {
      pill.className = "dorm-pill dorm-pill--warn";
      pill.textContent = `${bestPeer.label} ${fmtRatio(pg.rawTotal, bestPeer.rawTotal)} ${verb} · pgdorm ${pgVal}`;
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
    const showScale = state.metric !== "rtts";
    const scaleGroup = document.querySelector(".dorm-bbar__scale");
    const scaleSep = document.querySelector('[data-bench-sep="scale"]');
    if (scaleGroup) scaleGroup.hidden = !showScale;
    if (scaleSep) scaleSep.hidden = !showScale;
    document.querySelectorAll("[data-bench-scale]").forEach((btn) => {
      btn.setAttribute("aria-checked", String(btn.dataset.benchScale === state.scale));
      btn.disabled = !showScale;
    });

    const showLat = state.metric === "duration";
    const latGroup = document.querySelector(".dorm-bbar__lat");
    const latSep = document.querySelector('[data-bench-sep="latency"]');
    if (latGroup) latGroup.hidden = !showLat;
    if (latSep) latSep.hidden = !showLat;
    document.querySelectorAll("[data-bench-latency]").forEach((btn) => {
      btn.setAttribute("aria-checked", String(Number(btn.dataset.benchLatency) === state.latency));
      btn.disabled = !showLat;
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
    document.querySelectorAll("[data-bench-scale]").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (btn.disabled) return;
        state.scale = btn.dataset.benchScale;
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
