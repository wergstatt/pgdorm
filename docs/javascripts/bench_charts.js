// Interactive benchmark charts: sequential Metric -> Scale (Normalized/Raw) -> Latency controls,
// highlighted 100 baseline + nice vertical gridlines, PG% bar labels, animated transitions, and tooltips.
(() => {
  const STORE_KEY = "pgdorm.bench.view.v2";
  const SVG_NS = "http://www.w3.org/2000/svg";
  const ANIM_MS = 1000;
  const TONE_COLORS = {
    pgdorm: ["var(--dorm-d-primary,#1e508c)", "0.85"],
    fast: ["var(--dorm-d-ok,#146352)", "0.85"],
    peer: ["var(--dorm-d-muted,#61564c)", "0.65"],
  };

  const prefersReducedMotion = () =>
    typeof window !== "undefined" &&
    window.matchMedia &&
    window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  const easeOutCubic = (t) => 1 - Math.pow(1 - t, 3);
  const lerp = (a, b, t) => a + (b - a) * t;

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

  const fmtBytes = (b) => {
    if (b <= 0) return "0 B";
    if (b >= 1024 * 1024) return `${(b / (1024 * 1024)).toFixed(2)} MiB`;
    if (b >= 1024) return `${(b / 1024).toFixed(1)} KiB`;
    return `${Math.round(b)} B`;
  };

  const fmtIdx = (v) => {
    if (v <= 0) return "0";
    if (v < 10) return v.toFixed(1);
    return `${Math.round(v).toLocaleString("en-US")}`;
  };

  const posToLatency = (pos) => {
    if (pos <= 0) return 0;
    const raw = 0.25 * (Math.pow(101, pos / 100) - 1);
    if (raw < 1) return Math.round(raw * 20) / 20;
    if (raw < 10) return Math.round(raw * 10) / 10;
    return Math.round(raw * 2) / 2;
  };

  const latencyToPos = (ms) => {
    if (ms <= 0) return 0;
    return Math.max(0, Math.min(100, Math.round((Math.log(ms / 0.25 + 1) / Math.log(101)) * 100)));
  };

  const fmtLat = (ms) => {
    if (ms <= 0) return "0 ms";
    return ms < 1 ? `${ms.toFixed(2)} ms` : `${ms.toFixed(1)} ms`;
  };

  const loadState = () => {
    try {
      const s = JSON.parse(localStorage.getItem(STORE_KEY) || "{}");
      const metric = ["duration", "instructions", "rtts", "memory"].includes(s.metric)
        ? s.metric
        : "duration";
      const scale = ["normalized", "raw"].includes(s.scale) ? s.scale : "normalized";
      const rawLat = Number(s.latency);
      const latency = Number.isFinite(rawLat) && rawLat >= 0 && rawLat <= 25 ? rawLat : 1;
      const sort = ["order", "lead", "tightest"].includes(s.sort) ? s.sort : "order";
      return { metric, scale, latency, sort };
    } catch {
      return { metric: "duration", scale: "normalized", latency: 1, sort: "order" };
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

  const entryMetricValue = (e, state) => {
    if (state.metric === "duration") {
      return e.cpu_ms + e.server_ms + e.rtts * state.latency;
    }
    if (state.metric === "instructions") {
      return e.client_instr + e.server_instr;
    }
    if (state.metric === "memory") {
      return e.has_py_heap === false ? NaN : Number(e.peak_py_bytes) || 0;
    }
    return Number(e.rtts) || 0;
  };

  const geoMeanPeerRatio = (entries, state) => {
    const primary = entries.find((e) => e.is_primary) || entries[0];
    if (!primary) return null;
    const pgVal = entryMetricValue(primary, state);
    if (!Number.isFinite(pgVal) || pgVal <= 0) return null;
    let logSum = 0;
    let count = 0;
    for (const e of entries) {
      if (e.is_pgdorm) continue;
      const peerVal = entryMetricValue(e, state);
      if (Number.isFinite(peerVal) && peerVal > 0) {
        logSum += Math.log(peerVal / pgVal);
        count += 1;
      }
    }
    return count > 0 ? Math.exp(logSum / count) : null;
  };

  const specGeoMeanRatio = (spec, state) => {
    if (!spec) return null;
    if (spec.kind === "dual") {
      const l = geoMeanPeerRatio(spec.left || [], state);
      const r = geoMeanPeerRatio(spec.right || [], state);
      if (l !== null && r !== null) return Math.sqrt(l * r);
      return l !== null ? l : r;
    }
    return geoMeanPeerRatio(spec.rows || [], state);
  };

  const fmtRatio = (ratio) => {
    if (ratio >= 10) return `${ratio.toFixed(1)}×`;
    return `${ratio.toFixed(2)}×`;
  };

  const computeBase = (entries, state) => {
    const primary = entries.find((e) => e.is_primary) || entries[0];
    if (!primary) return 1;
    if (state.metric === "duration") {
      return Math.max(primary.cpu_ms + primary.server_ms + primary.rtts * state.latency, 1e-6);
    }
    if (state.metric === "instructions") {
      return Math.max(primary.client_instr + primary.server_instr, 1);
    }
    if (state.metric === "memory") {
      return Math.max(Number(primary.peak_py_bytes) || 0, 1);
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
      const netPct = tot > 0 ? Math.round((n / tot) * 100) : 0;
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
        netPct,
        valText,
        tipTitle: `${e.label} · ${titleSuffix}`,
        tipDetail: `Client ${fmtMs(c)} · PG ${fmtMs(s)} (${pgPct}%) · Net ${fmtMs(n)} (${netPct}%, ${e.rtts} RTT)`,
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
        netPct: 0,
        valText,
        tipTitle: `${e.label} · ${titleSuffix}`,
        tipDetail: `Client ${fmtInstr(c)} · PG Server ${fmtInstr(s)} (${pgPct}%)`,
      };
    }
    if (state.metric === "memory") {
      if (e.has_py_heap === false) {
        return {
          ...e,
          isNA: true,
          rawTotal: Infinity,
          total: 0,
          client: 0,
          server: 0,
          network: 0,
          pgPct: 0,
          netPct: 0,
          valText: "N/A (Rust)",
          tipTitle: `${e.label} · N/A (native Rust)`,
          tipDetail: "Native Rust binary — no Python heap (measured via CPython tracemalloc)",
        };
      }
      const peak = Math.max(Number(e.peak_py_bytes) || 0, 0);
      const retained = Math.min(Math.max(Number(e.retained_py_bytes) || 0, 0), peak);
      const transient = Math.max(0, peak - retained);
      const transPct = peak > 0 ? Math.round((transient / peak) * 100) : 0;
      const dispTot = scaleVal(peak);
      const valText = norm ? fmtIdx(dispTot) : fmtBytes(peak);
      const titleSuffix = norm ? `${fmtIdx(dispTot)} (${fmtBytes(peak)})` : fmtBytes(peak);
      return {
        ...e,
        isNA: false,
        rawTotal: peak,
        total: dispTot,
        client: scaleVal(retained),
        server: scaleVal(transient),
        network: 0,
        pgPct: transPct,
        netPct: 0,
        valText,
        tipTitle: `${e.label} · ${titleSuffix}`,
        tipDetail: `Peak Py ${fmtBytes(peak)} · Retained ${fmtBytes(retained)} · Transient ${fmtBytes(transient)} (${transPct}%)`,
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
      netPct: 0,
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
    if (state.metric === "memory") {
      const k = 1024;
      const m = k * 1024;
      const cands = [256, 512, k, 2 * k, 5 * k, 10 * k, 25 * k, 50 * k, 100 * k, 250 * k, 512 * k, m, 2 * m, 5 * m, 10 * m, 20 * m, 50 * m];
      const step = cands.find((s) => safeMax / s <= targetCount) || Math.ceil(safeMax / targetCount / m) * m;
      const axisMax = Math.max(step, Math.ceil(safeMax / step) * step);
      const ticks = [];
      for (let v = 0; v <= axisMax + 1e-6; v += step) ticks.push(v);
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
    if (state.metric === "memory") return fmtBytes(v);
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

  const segmentWidths = (row, fillW) => {
    if ((row.server <= 0 && row.network <= 0) || row.total <= 0) {
      return { cw: fillW, sw: 0, nw: 0 };
    }
    const cw = fillW * (row.client / row.total);
    const sw = fillW * (row.server / row.total);
    const nw = Math.max(0, fillW - cw - sw);
    return { cw, sw, nw };
  };

  const barSegmentsSvg = (x, y, barH, segs, tone, pgPct, netPct, prefix, clipId, defs) => {
    const tkey = tone === "fast" || tone === "pgdorm" ? tone : "peer";
    const totalW = Math.max(5, segs.cw + segs.sw + segs.nw);
    defs.push(`<clipPath id="${clipId}"><rect x="${x}" y="${y}" width="${totalW.toFixed(1)}" height="${barH}" rx="4"/></clipPath>`);
    const parts = [`<g clip-path="url(#${clipId})">`];
    let cur = x;
    if (segs.cw > 0.05) {
      parts.push(`<rect x="${cur.toFixed(1)}" y="${y}" width="${segs.cw.toFixed(1)}" height="${barH}" class="b-${tkey}"/>`);
      cur += segs.cw;
    }
    let pgMidX = null;
    if (segs.sw > 0.05) {
      if (cur > x + 1) parts.push(`<line x1="${cur.toFixed(1)}" y1="${y}" x2="${cur.toFixed(1)}" y2="${y + barH}" class="b-div"/>`);
      parts.push(`<rect x="${cur.toFixed(1)}" y="${y}" width="${segs.sw.toFixed(1)}" height="${barH}" fill="url(#${prefix}-hatch-${tkey})"/>`);
      if (segs.sw >= 34 && pgPct > 0) pgMidX = cur + segs.sw / 2;
      cur += segs.sw;
    }
    let netMidX = null;
    if (segs.nw > 0.05) {
      if (cur > x + 1) parts.push(`<line x1="${cur.toFixed(1)}" y1="${y}" x2="${cur.toFixed(1)}" y2="${y + barH}" class="b-div"/>`);
      parts.push(`<rect x="${cur.toFixed(1)}" y="${y}" width="${segs.nw.toFixed(1)}" height="${barH}" fill="url(#${prefix}-dots-${tkey})"/>`);
      if (segs.nw >= 34 && netPct > 0) netMidX = cur + segs.nw / 2;
    }
    parts.push("</g>");
    if (pgMidX !== null) {
      parts.push(
        `<text x="${pgMidX.toFixed(1)}" y="${(y + barH / 2 + 3.5).toFixed(1)}" text-anchor="middle" class="b-pgpct">${pgPct}%</text>`
      );
    }
    if (netMidX !== null) {
      parts.push(
        `<text x="${netMidX.toFixed(1)}" y="${(y + barH / 2 + 3.5).toFixed(1)}" text-anchor="middle" class="b-pgpct">${netPct}%</text>`
      );
    }
    return parts.join("");
  };

  const lblCls = (t) => (t === "fast" ? "b-lbl-ok" : t === "pgdorm" ? "b-lbl-b" : "b-lbl");

  const modeSubtitle = (spec, state) => {
    const norm = isNorm(state);
    if (state.metric === "duration") {
      const latLbl =
        state.latency === 0
          ? "Local · 0 ms"
          : Math.abs(state.latency - 1) < 0.05
            ? "Same-AZ · 1.0 ms/RTT"
            : Math.abs(state.latency - 10) < 0.05
              ? "Cross-Region · 10.0 ms/RTT"
              : `${fmtLat(state.latency)}/RTT`;
      return norm
        ? `${spec.subtitle} · Normalized Duration (pgdorm = 100 · ${latLbl})`
        : `${spec.subtitle} · Duration (${latLbl})`;
    }
    if (state.metric === "instructions") {
      return norm
        ? `${spec.subtitle} · Normalized Instructions (pgdorm = 100)`
        : `${spec.subtitle} · Hardware Instructions (Client + PG)`;
    }
    if (state.metric === "memory") {
      return norm
        ? `${spec.subtitle} · Normalized Peak Py Heap (pgdorm = 100)`
        : `${spec.subtitle} · Peak Python Heap (tracemalloc · Retained + Transient)`;
    }
    return `${spec.subtitle} · Wire Round-Trips (lower is better)`;
  };

  const sortRows = (a, b) => (Boolean(a.isNA) !== Boolean(b.isNA) ? (a.isNA ? 1 : -1) : a.total - b.total);

  const planSingle = (spec, state) => {
    const base = computeBase(spec.rows, state);
    const rows = spec.rows.map((e) => computeRow(e, state, base)).sort(sortRows);
    const w = 760, top = 72, rowH = 30, barH = 18, barX = 166, barW = 566;
    const rawMax = Math.max(...rows.filter((r) => !r.isNA).map((r) => r.total), 0.001);
    const { axisMax, ticks } = niceTicks(rawMax, state, 5);
    const frame = {};
    rows.forEach((r, idx) => {
      const y = top + idx * rowH;
      if (r.isNA) {
        frame[r.label] = { y, cw: 0, sw: 0, nw: 0, pgPct: 0, netPct: 0 };
      } else {
        const fillW = Math.max(5, (r.total / axisMax) * barW);
        frame[r.label] = { y, ...segmentWidths(r, fillW), pgPct: r.pgPct, netPct: r.netPct };
      }
    });
    return { kind: "single", spec, state, rows, w, top, rowH, barH, barX, barW, axisMax, ticks, frame };
  };

  const drawSingleFrame = (plan, frameMap) => {
    const { spec, state, rows, w, top, rowH, barH, barX, barW, axisMax, ticks } = plan;
    const yBot = top + rows.length * rowH - 6;
    const h = top + rows.length * rowH + 46;
    const defs = [patternsSvg(spec.id_prefix)];
    const body = [
      `<rect width="${w}" height="${h}" class="b-bg"/>`,
      `<text x="20" y="28" class="b-h">${esc(spec.title)}</text>`,
      `<text x="20" y="48" class="b-s">${esc(modeSubtitle(spec, state))}</text>`,
      `<line x1="20" y1="60" x2="${w - 20}" y2="60" class="b-line"/>`,
      gridAndAxisSvg(barX, barW, top - 4, yBot, axisMax, ticks, state),
    ];
    rows.forEach((r, idx) => {
      const f = frameMap[r.label];
      const y = f.y;
      const midY = (y + barH / 2 + 4).toFixed(1);
      const barInner = r.isNA
        ? `<text x="${barX + 8}" y="${midY}" class="b-s">N/A · native Rust binary (no Python heap)</text>`
        : barSegmentsSvg(barX, y, barH, f, r.tone, Math.round(f.pgPct), Math.round(f.netPct), spec.id_prefix, `${spec.id_prefix}-clip-${idx}`, defs);
      body.push(
        `<g class="b-row" role="img" tabindex="0" data-tip-title="${esc(r.tipTitle)}" data-tip-detail="${esc(r.tipDetail)}" aria-label="${esc(r.tipTitle + " — " + r.tipDetail)}">` +
          `<text x="${barX - 10}" y="${midY}" text-anchor="end" class="${lblCls(r.tone)}">${esc(r.label)}</text>` +
          `<rect x="${barX}" y="${y.toFixed(1)}" width="${barW}" height="${barH}" rx="4" class="b-track"/>` +
          barInner +
          `</g>`
      );
    });
    const segDesc =
      state.metric === "memory"
        ? "Solid = Retained Py Heap · hatched = Transient Peak % · lower is better"
        : "% inside hatched / dotted segments = PG Server / Network share · lower is better";
    const footNote = isNorm(state)
      ? `Dashed blue line = 100 (pgdorm baseline) · ${segDesc}`
      : `Hover or focus any bar for exact numbers · ${segDesc}`;
    body.push(`<text x="20" y="${h - 10}" class="b-s">${footNote}</text>`);
    return wrapSvg(w, h, spec.title, defs, body);
  };

  const planDual = (spec, state) => {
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
    const gl = niceTicks(Math.max(...lRows.map((r) => r.total), 0.001), state, 4);
    const gr = niceTicks(Math.max(...rRows.map((r) => r.total), 0.001), state, 4);
    const frame = {};
    labels.forEach((lbl, idx) => {
      const y = top + idx * rowH;
      const lr = lMap[lbl], rr = rMap[lbl];
      const lW = Math.max(5, (lr.total / gl.axisMax) * lw);
      const rW = Math.max(5, (rr.total / gr.axisMax) * rw);
      frame[lbl] = {
        y,
        l: { ...segmentWidths(lr, lW), pgPct: lr.pgPct, netPct: lr.netPct },
        r: { ...segmentWidths(rr, rW), pgPct: rr.pgPct, netPct: rr.netPct },
      };
    });
    return { kind: "dual", spec, state, left: lRows, right: rRows, lMap, rMap, labels, w, top, rowH, barH, lx, lw, rx, rw, gl, gr, frame };
  };

  const drawDualFrame = (plan, frameMap) => {
    const { spec, state, lMap, rMap, labels, w, top, rowH, barH, lx, lw, rx, rw, gl, gr } = plan;
    const yBot = top + labels.length * rowH - 6;
    const h = top + labels.length * rowH + 46;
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
      const f = frameMap[lbl];
      const y = f.y;
      const midY = (y + barH / 2 + 4).toFixed(1);
      const lr = lMap[lbl], rr = rMap[lbl];
      body.push(`<text x="${lx - 10}" y="${midY}" text-anchor="end" class="${lblCls(lr.tone)}">${esc(lbl)}</text>`);
      for (const [px, pw, row, segs, side, tag] of [
        [lx, lw, lr, f.l, "l", "Export"],
        [rx, rw, rr, f.r, "r", "Ingest"],
      ]) {
        const tt = `${tag} · ${row.tipTitle}`;
        body.push(
          `<g class="b-row" role="img" tabindex="0" data-tip-title="${esc(tt)}" data-tip-detail="${esc(row.tipDetail)}" aria-label="${esc(tt + " — " + row.tipDetail)}">` +
            `<rect x="${px}" y="${y.toFixed(1)}" width="${pw}" height="${barH}" rx="4" class="b-track"/>` +
            barSegmentsSvg(px, y, barH, segs, row.tone, Math.round(segs.pgPct), Math.round(segs.netPct), spec.id_prefix, `${spec.id_prefix}-clip-${side}-${idx}`, defs) +
            `</g>`
        );
      }
    });
    body.push(`<text x="20" y="${h - 10}" class="b-s">Hover or focus any bar for exact numbers · lower is better</text>`);
    return wrapSvg(w, h, spec.title, defs, body);
  };

  const interpFrame = (kind, prev, next, t) => {
    const out = {};
    for (const [k, nf] of Object.entries(next)) {
      const pf = prev[k] || nf;
      if (kind === "single") {
        out[k] = {
          y: lerp(pf.y, nf.y, t),
          cw: lerp(pf.cw, nf.cw, t),
          sw: lerp(pf.sw, nf.sw, t),
          nw: lerp(pf.nw, nf.nw, t),
          pgPct: lerp(pf.pgPct, nf.pgPct, t),
          netPct: lerp(pf.netPct, nf.netPct, t),
        };
      } else {
        out[k] = {
          y: lerp(pf.y, nf.y, t),
          l: {
            cw: lerp(pf.l.cw, nf.l.cw, t),
            sw: lerp(pf.l.sw, nf.l.sw, t),
            nw: lerp(pf.l.nw, nf.l.nw, t),
            pgPct: lerp(pf.l.pgPct, nf.l.pgPct, t),
            netPct: lerp(pf.l.netPct, nf.l.netPct, t),
          },
          r: {
            cw: lerp(pf.r.cw, nf.r.cw, t),
            sw: lerp(pf.r.sw, nf.r.sw, t),
            nw: lerp(pf.r.nw, nf.r.nw, t),
            pgPct: lerp(pf.r.pgPct, nf.r.pgPct, t),
            netPct: lerp(pf.r.netPct, nf.r.netPct, t),
          },
        };
      }
    }
    return out;
  };

  const wrapSvg = (w, h, title, defs, body) =>
    `<svg xmlns="${SVG_NS}" class="dorm-diagram" viewBox="0 0 ${w} ${h}" role="img" aria-label="${esc(title)}">` +
    `<title>${esc(title)}</title>` +
    `<style>` +
    `.b-bg{fill:var(--dorm-d-bg,#fffdf8)}.b-track{fill:var(--dorm-d-panel,#efe9dc);fill-opacity:0.6}` +
    `.b-line{stroke:var(--dorm-d-line,#ddd4c4);stroke-width:1}` +
    `.b-grid{stroke:var(--dorm-d-line,#d4cab8);stroke-width:1;stroke-dasharray:2 3}` +
    `.b-grid-base{stroke:var(--dorm-d-primary,#1e508c);stroke-width:1.4;stroke-dasharray:3 2;stroke-opacity:0.85}` +
    `.b-div{stroke:var(--dorm-d-bg,#fffdf8);stroke-width:1.2;stroke-opacity:0.9}` +
    `.b-pgdorm{fill:var(--dorm-d-primary,#1e508c)}.b-fast{fill:var(--dorm-d-ok,#146352)}` +
    `.b-peer{fill:var(--dorm-d-muted,#61564c);fill-opacity:0.58}` +
    `.b-row{cursor:pointer}.b-row:hover .b-track,.b-row:focus .b-track{stroke:var(--dorm-primary,#1e508c);stroke-width:1.2}` +
    `.b-h{font:700 15px "Source Sans 3",system-ui,sans-serif;fill:var(--dorm-d-ink,#1e1915)}` +
    `.b-s{font:500 11.5px "Source Sans 3",system-ui,sans-serif;fill:var(--dorm-d-muted,#61564c)}` +
    `.b-sh{font:700 12px "Source Sans 3",system-ui,sans-serif;fill:var(--dorm-d-ink,#1e1915)}` +
    `.b-lbl{font:500 12px "Source Sans 3",system-ui,sans-serif;fill:var(--dorm-d-ink,#1e1915)}` +
    `.b-lbl-b{font:700 12px "Source Sans 3",system-ui,sans-serif;fill:var(--dorm-d-primary,#1e508c)}` +
    `.b-lbl-ok{font:700 12px "Source Sans 3",system-ui,sans-serif;fill:var(--dorm-d-ok,#146352)}` +
    `.b-axis{font:500 10px "JetBrains Mono",ui-monospace,monospace;fill:var(--dorm-d-muted,#61564c)}` +
    `.b-axis-base{font:700 10px "JetBrains Mono",ui-monospace,monospace;fill:var(--dorm-d-primary,#1e508c)}` +
    `.b-pgpct{font:700 10px "JetBrains Mono",ui-monospace,monospace;fill:var(--dorm-d-ink,#1e1915);` +
    `paint-order:stroke;stroke:var(--dorm-d-bg,#fffdf8);stroke-width:3.5px;stroke-linejoin:round;pointer-events:none}` +
    `</style><defs>${defs.join("")}</defs>${body.join("")}</svg>`;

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

  const syncToolbar = (state, hasMosaic) => {
    document.querySelectorAll("[data-bench-metric]").forEach((btn) => {
      btn.setAttribute("aria-checked", String(btn.dataset.benchMetric === state.metric));
    });
    const showScale = state.metric !== "rtts";
    const scaleGroup = document.querySelector(".dorm-bbar__scale");
    if (scaleGroup) scaleGroup.hidden = !showScale;
    document.querySelectorAll("[data-bench-scale]").forEach((btn) => {
      btn.setAttribute("aria-checked", String(btn.dataset.benchScale === state.scale));
      btn.disabled = !showScale;
    });

    const showLat = state.metric === "duration";
    const latGroup = document.querySelector(".dorm-bbar__lat");
    if (latGroup) latGroup.hidden = !showLat;
    const pos = latencyToPos(state.latency);
    document.querySelectorAll("[data-bench-latency-slider]").forEach((sl) => {
      sl.value = String(pos);
      sl.disabled = !showLat;
    });
    document.querySelectorAll("[data-bench-latency-readout]").forEach((el) => {
      el.textContent = fmtLat(state.latency);
    });
    document.querySelectorAll("[data-bench-latency]").forEach((btn) => {
      const match = Math.abs(Number(btn.dataset.benchLatency) - state.latency) < 0.05;
      btn.setAttribute("aria-checked", String(match));
      btn.disabled = !showLat;
    });

    const sortGroup = document.querySelector(".dorm-bbar__sort");
    if (sortGroup) sortGroup.hidden = !hasMosaic;
    document.querySelectorAll("[data-bench-sort]").forEach((btn) => {
      btn.setAttribute("aria-checked", String(btn.dataset.benchSort === state.sort));
      btn.disabled = !hasMosaic;
    });

    const showSrv = state.metric === "duration" || state.metric === "instructions" || state.metric === "memory";
    const showNet = state.metric === "duration" && state.latency > 0;
    const legS = document.querySelector('[data-leg="server"]');
    const legN = document.querySelector('[data-leg="network"]');
    const legC = document.querySelector('[data-leg="client"]');
    if (legC) {
      legC.lastChild.textContent =
        state.metric === "rtts" ? "Wire RTTs" : state.metric === "memory" ? "Retained Py" : "Client";
    }
    if (legS) {
      legS.lastChild.textContent = state.metric === "memory" ? "Transient Peak" : "PG Server";
      legS.hidden = !showSrv;
    }
    if (legN) legN.hidden = !showNet;
  };

  const syncMosaicTiles = (mosaic, data, state) => {
    if (!mosaic) return;
    const tiles = Array.from(mosaic.querySelectorAll(":scope > .dorm-tile"));
    if (tiles.length < 2) return;
    const scored = tiles.map((tile, idx) => {
      if (!tile.dataset.benchOrder) {
        tile.dataset.benchOrder = String(idx);
      }
      const order = Number(tile.dataset.benchOrder);
      const chart = tile.querySelector(".dorm-bchart[data-bench-scenario]");
      const sc = chart ? chart.dataset.benchScenario : null;
      const ratio = sc ? specGeoMeanRatio(data[sc], state) : null;
      const kicker = tile.querySelector(".dorm-tile__kicker");
      if (kicker && ratio !== null) {
        let badge = kicker.querySelector(".dorm-tile__geo");
        if (!badge) {
          badge = document.createElement("span");
          badge.className = "dorm-tile__geo";
          kicker.appendChild(badge);
        }
        const tone = ratio >= 1.15 ? "ok" : ratio < 0.95 ? "warn" : "muted";
        badge.className = `dorm-tile__geo dorm-tile__geo--${tone}`;
        badge.textContent = `GeoMean peers ${fmtRatio(ratio)}`;
        badge.title =
          `Geometric mean of peer / pgdorm ratio (${fmtRatio(ratio)}) for active metric — ` +
          `higher means pgdorm leads more, <1.00× means peers average lower`;
      } else if (kicker) {
        const stale = kicker.querySelector(".dorm-tile__geo");
        if (stale) stale.remove();
      }
      return { tile, order, ratio };
    });
    if (state.sort === "order") {
      scored.sort((a, b) => a.order - b.order);
    } else if (state.sort === "lead") {
      scored.sort((a, b) => {
        const ra = a.ratio === null ? -Infinity : a.ratio;
        const rb = b.ratio === null ? -Infinity : b.ratio;
        return rb !== ra ? rb - ra : a.order - b.order;
      });
    } else if (state.sort === "tightest") {
      scored.sort((a, b) => {
        const ra = a.ratio === null ? Infinity : a.ratio;
        const rb = b.ratio === null ? Infinity : b.ratio;
        return ra !== rb ? ra - rb : a.order - b.order;
      });
    }
    const frag = document.createDocumentFragment();
    for (const item of scored) {
      frag.appendChild(item.tile);
    }
    mosaic.appendChild(frag);
  };

  const init = () => {
    const dataEl = document.getElementById("dorm-bench-data");
    const tip = document.getElementById("dorm-btip");
    if (!dataEl || !tip) return;
    const rawData = dataEl.content ? dataEl.content.textContent : dataEl.textContent;
    const data = JSON.parse(rawData || "{}");
    const state = loadState();
    const prevFrames = new Map();
    let rafId = 0;
    const mosaic = document.querySelector(".dorm-mosaic:not(.dorm-mosaic--single)");
    const hasMosaic = Boolean(mosaic && mosaic.querySelectorAll(":scope > .dorm-tile").length > 1);

    const renderAll = (animate) => {
      if (rafId) {
        cancelAnimationFrame(rafId);
        rafId = 0;
      }
      syncToolbar(state, hasMosaic);
      if (hasMosaic) {
        syncMosaicTiles(mosaic, data, state);
      }
      tip.hidden = true;
      const items = [];
      document.querySelectorAll(".dorm-bchart[data-bench-scenario]").forEach((box) => {
        const sc = box.dataset.benchScenario;
        const spec = data[sc];
        if (!spec) return;
        const plan = spec.kind === "dual" ? planDual(spec, state) : planSingle(spec, state);
        const prev = prevFrames.get(sc);
        items.push({ box, sc, plan, prev });
      });

      const draw = (plan, frameMap) =>
        plan.kind === "dual" ? drawDualFrame(plan, frameMap) : drawSingleFrame(plan, frameMap);

      if (!animate || prefersReducedMotion() || !items.some((it) => it.prev)) {
        for (const { box, sc, plan } of items) {
          box.innerHTML = draw(plan, plan.frame);
          bindTooltips(box, tip);
          prevFrames.set(sc, plan.frame);
        }
        return;
      }

      const start = performance.now();
      const step = (now) => {
        const rawT = Math.min(1, (now - start) / ANIM_MS);
        const t = easeOutCubic(rawT);
        for (const { box, sc, plan, prev } of items) {
          const cur = prev ? interpFrame(plan.kind, prev, plan.frame, t) : plan.frame;
          box.innerHTML = draw(plan, cur);
          prevFrames.set(sc, cur);
        }
        if (rawT < 1) {
          rafId = requestAnimationFrame(step);
        } else {
          rafId = 0;
          for (const { box, sc, plan } of items) {
            box.innerHTML = draw(plan, plan.frame);
            bindTooltips(box, tip);
            prevFrames.set(sc, plan.frame);
          }
        }
      };
      rafId = requestAnimationFrame(step);
    };

    document.querySelectorAll("[data-bench-metric]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.metric = btn.dataset.benchMetric;
        saveState(state);
        renderAll(true);
      });
    });
    document.querySelectorAll("[data-bench-scale]").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (btn.disabled) return;
        state.scale = btn.dataset.benchScale;
        saveState(state);
        renderAll(true);
      });
    });
    document.querySelectorAll("[data-bench-latency]").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (btn.disabled) return;
        state.latency = Number(btn.dataset.benchLatency);
        saveState(state);
        renderAll(true);
      });
    });
    document.querySelectorAll("[data-bench-latency-slider]").forEach((sl) => {
      sl.addEventListener("input", () => {
        if (sl.disabled) return;
        state.latency = posToLatency(Number(sl.value));
        saveState(state);
        renderAll(false);
      });
    });
    document.querySelectorAll("[data-bench-sort]").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (btn.disabled) return;
        state.sort = btn.dataset.benchSort;
        saveState(state);
        renderAll(false);
      });
    });
    renderAll(false);
  };

  if (typeof document$ !== "undefined") {
    document$.subscribe(init);
  } else {
    document.addEventListener("DOMContentLoaded", init);
  }
})();
