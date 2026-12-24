/* Zero-dependency SVG chart engine: line (raw + EMA), multi-seed band, Pareto scatter */

const Charts = (() => {
  const PALETTE = [
    "#10b981",
    "#38bdf8",
    "#f59e0b",
    "#ef4444",
    "#8b5cf6",
    "#06b6d4",
    "#ec4899",
    "#84cc16",
    "#f97316",
    "#64748b",
  ];
  const FONT =
    "-apple-system, BlinkMacSystemFont, 'Helvetica Neue', Arial, sans-serif";
  const TICK = 'font-size="10" fill="currentColor" fill-opacity="0.6"';

  function niceTicks(min, max, count = 5) {
    if (!Number.isFinite(min) || !Number.isFinite(max)) return [0, 1];
    if (min === max) return [min - 1, min, min + 1];
    const rawStep = (max - min) / Math.max(1, count - 1);
    const mag = Math.pow(10, Math.floor(Math.log10(rawStep)));
    const norm = rawStep / mag;
    const step = (norm < 1.5 ? 1 : norm < 3 ? 2 : norm < 7 ? 5 : 10) * mag;
    const ticks = [];
    for (
      let v = Math.floor(min / step) * step;
      v <= max + step * 0.5;
      v += step
    ) {
      ticks.push(Number(v.toPrecision(6)));
      if (ticks.length > 12) break;
    }
    return ticks;
  }

  function fmtAxis(v) {
    const a = Math.abs(v);
    if (a === 0) return "0";
    if (a >= 1e6) return (v / 1e6).toFixed(1) + "M";
    if (a >= 1e3) return (v / 1e3).toFixed(1) + "k";
    if (a < 0.01) return v.toExponential(1);
    return Number(v.toPrecision(4)).toString();
  }

  const emptyHtml = (msg) => `<div class="chart-empty">${Utils.esc(msg)}</div>`;

  // Draw at the container's real pixel width so axis text stays 10px instead of
  // scaling with the viewBox; full-width charts are capped at 360px tall.
  function chartSize(container, opts, defW, defH) {
    let W = opts.width;
    if (!W) {
      const measured = Math.round(container.clientWidth || 0);
      W = measured >= 240 ? measured : defW;
    }
    const H =
      opts.height ||
      Math.round(Math.min(360, Math.max(defH, (W * defH) / defW)));
    return { W, H };
  }

  const redrawers = new WeakMap();
  const pendingResizes = new Map();
  let resizeRaf = 0;
  function flushResizes() {
    resizeRaf = 0;
    for (const [target, width] of pendingResizes) {
      const last = redrawers.get(target);
      if (!last) continue;
      if (!target.isConnected) {
        resizeObserver?.unobserve(target);
        redrawers.delete(target);
      } else if (width >= 240 && Math.abs(width - last.width) > 24) {
        last.redraw(width);
      }
    }
    pendingResizes.clear();
  }
  const resizeObserver =
    typeof ResizeObserver === "function"
      ? new ResizeObserver((entries) => {
          for (const entry of entries) {
            const target = entry.target;
            const last = redrawers.get(target);
            if (!last) continue;
            if (!target.isConnected) {
              resizeObserver.unobserve(target);
              redrawers.delete(target);
              continue;
            }
            const width = Math.round(
              entry.contentRect ? entry.contentRect.width : target.clientWidth || 0,
            );
            if (width >= 240 && Math.abs(width - last.width) > 24) {
              pendingResizes.set(target, width);
            }
          }
          if (pendingResizes.size && !resizeRaf) {
            resizeRaf =
              typeof requestAnimationFrame === "function"
                ? requestAnimationFrame(flushResizes)
                : setTimeout(flushResizes, 16);
          }
        })
      : null;

  function redrawOnResize(container, opts, width, redraw) {
    if (!resizeObserver || opts.fixedWidth) return;
    redrawers.set(container, { width, redraw });
    resizeObserver.observe(container);
  }

  function padExtent(box, ratio) {
    if (box.minX === box.maxX) {
      box.minX -= 1;
      box.maxX += 1;
    }
    if (box.minY === box.maxY) {
      box.minY -= 0.5;
      box.maxY += 0.5;
    }
    const yPad = (box.maxY - box.minY) * ratio;
    box.minY -= yPad;
    box.maxY += yPad;
    return box;
  }

  function buildFrame(box, size, pad, logY = false) {
    const { W, H } = size;
    const plotW = W - pad.left - pad.right;
    const plotH = H - pad.top - pad.bottom;
    const sx = (x) =>
      pad.left + ((x - box.minX) / (box.maxX - box.minX)) * plotW;
    const syRaw = (v) =>
      pad.top + (1 - (v - box.minY) / (box.maxY - box.minY)) * plotH;
    const sy = logY ? (y) => syRaw(Math.log10(Math.max(1e-12, y))) : syRaw;
    const inY = (t) => t >= box.minY && t <= box.maxY;
    const inX = (t) => t >= box.minX && t <= box.maxX;
    const grid = [
      ...niceTicks(box.minY, box.maxY, 5)
        .filter(inY)
        .map((t) => {
          const py = syRaw(t);
          const lbl = logY ? fmtAxis(Math.pow(10, t)) : fmtAxis(t);
          return `<line x1="${pad.left}" y1="${py.toFixed(1)}" x2="${W - pad.right}" y2="${py.toFixed(1)}" stroke="currentColor" stroke-opacity="0.08"/>
          <text x="${pad.left - 6}" y="${(py + 3).toFixed(1)}" text-anchor="end" ${TICK}>${lbl}</text>`;
        }),
      ...niceTicks(box.minX, box.maxX, 6)
        .filter(inX)
        .map(
          (t) =>
            `<text x="${sx(t).toFixed(1)}" y="${H - pad.bottom + 14}" text-anchor="middle" ${TICK}>${fmtAxis(t)}</text>`,
        ),
      `<line x1="${pad.left}" y1="${H - pad.bottom}" x2="${W - pad.right}" y2="${H - pad.bottom}" stroke="currentColor" stroke-opacity="0.25"/>`,
    ].join("");
    return { sx, sy, plotW, plotH, grid };
  }

  function chartShell(size, inner, opts, legend = "") {
    const head = legend ? `<div class="chart-legend">${legend}</div>` : "";
    return `${head}<div class="chart-plot">
        <svg class="chart-svg" viewBox="0 0 ${size.W} ${size.H}" xmlns="http://www.w3.org/2000/svg"
             font-family="${FONT}" role="img" aria-label="${Utils.esc(opts.ariaLabel || "")}">${inner}</svg>
        <div class="chart-tooltip hidden" role="presentation"></div>
      </div>`;
  }

  const crosshairSvg = (pad, H) =>
    `<line class="crosshair" x1="0" y1="${pad.top}" x2="0" y2="${H - pad.bottom}" stroke="currentColor" stroke-dasharray="3 3" stroke-opacity="0"/>`;

  const xLabelSvg = (size, pad, label) =>
    `<text x="${size.W - pad.right}" y="${size.H - 3}" text-anchor="end" ${TICK}>${Utils.esc(label)}</text>`;

  const legendItem = (color, label) =>
    `<span class="legend-item"><span class="legend-swatch" style="background:${color}"></span>${Utils.esc(label)}</span>`;

  const tipRow = (color, label, value) =>
    `<div class="tip-row"><span class="legend-swatch" style="background:${color}"></span><span class="tip-label">${Utils.esc(label)}</span><span class="tip-val">${value}</span></div>`;

  function nearest(points, xVal, getX = (p) => p[0]) {
    const n = points.length;
    if (n <= 1) return points[0];
    if (xVal <= getX(points[0])) return points[0];
    if (xVal >= getX(points[n - 1])) return points[n - 1];
    let lo = 0;
    let hi = n - 1;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (getX(points[mid]) < xVal) lo = mid + 1;
      else hi = mid;
    }
    const prev = points[lo - 1];
    const curr = points[lo];
    return Math.abs(getX(prev) - xVal) <= Math.abs(getX(curr) - xVal)
      ? prev
      : curr;
  }

  function xFromEvent(ev, svg, geo, cachedRect = null) {
    const rect = cachedRect || svg.getBoundingClientRect();
    const mx = ((ev.clientX - rect.left) / (rect.width || 1)) * geo.W;
    return {
      mx,
      xVal:
        geo.box.minX +
        ((mx - geo.pad.left) / geo.plotW) * (geo.box.maxX - geo.box.minX),
    };
  }

  let rectEpoch = 0;
  if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
    const bumpRectEpoch = () => {
      rectEpoch += 1;
    };
    window.addEventListener("scroll", bumpRectEpoch, {
      capture: true,
      passive: true,
    });
    window.addEventListener("resize", bumpRectEpoch, { passive: true });
  }

  function attachHover(container, geo, rowsAt) {
    const svg = container.querySelector("svg");
    const tip = container.querySelector(".chart-tooltip");
    const cross = svg.querySelector(".crosshair");
    let rect = null;
    let seenEpoch = -1;
    let rafId = 0;
    let pendingEv = null;
    const hide = () => {
      if (rafId) {
        cancelAnimationFrame(rafId);
        rafId = 0;
      }
      pendingEv = null;
      rect = null;
      seenEpoch = -1;
      tip.classList.add("hidden");
      cross.setAttribute("stroke-opacity", "0");
    };
    const update = () => {
      rafId = 0;
      const ev = pendingEv;
      if (!ev) return;
      if (!rect || seenEpoch !== rectEpoch) {
        rect = svg.getBoundingClientRect();
        seenEpoch = rectEpoch;
      }
      const { mx, xVal } = xFromEvent(ev, svg, geo, rect);
      if (mx < geo.pad.left || mx > geo.W - geo.pad.right) return hide();
      cross.setAttribute("x1", mx.toFixed(1));
      cross.setAttribute("x2", mx.toFixed(1));
      cross.setAttribute("stroke-opacity", "0.5");
      tip.innerHTML = `<div class="tip-x">${Utils.esc(geo.xLabel)} ${fmtAxis(xVal)}</div>${rowsAt(xVal)}`;
      tip.classList.remove("hidden");
      const leftPct = (mx / geo.W) * 100;
      const xPx = (mx / geo.W) * (rect.width || geo.W);
      tip.style.transform =
        leftPct > 60
          ? `translate3d(${Math.round(xPx - 10)}px, 0, 0) translateX(-100%)`
          : `translate3d(${Math.round(xPx + 10)}px, 0, 0)`;
    };
    svg.addEventListener("pointerenter", () => {
      rect = svg.getBoundingClientRect();
      seenEpoch = rectEpoch;
    });
    svg.addEventListener("pointermove", (ev) => {
      pendingEv = ev;
      if (!rafId) rafId = requestAnimationFrame(update);
    });
    svg.addEventListener("pointerleave", hide);
  }

  // ---- Line chart ----

  function prepareSeries(seriesList, logY, ema) {
    return seriesList
      .map((s, idx) => {
        let raw = (s.points || []).filter(
          (p) => Number.isFinite(p[0]) && Number.isFinite(p[1]),
        );
        if (logY) raw = raw.filter((p) => p[1] > 0);
        const points = ema > 0 ? Utils.applyEma(raw, ema) : raw;
        return {
          label: s.label || s.run_name || s.run_id,
          color: s.color || PALETTE[idx % PALETTE.length],
          dashed: !!s.dashed,
          inLegend: s.inLegend !== false,
          raw,
          points,
        };
      })
      .filter((s) => s.points.length > 0);
  }

  function lineExtent(prepared, logY) {
    const box = {
      minX: Infinity,
      maxX: -Infinity,
      minY: Infinity,
      maxY: -Infinity,
    };
    for (const s of prepared) {
      for (const [x, y] of s.raw) {
        const yv = logY ? Math.log10(y) : y;
        box.minX = Math.min(box.minX, x);
        box.maxX = Math.max(box.maxX, x);
        box.minY = Math.min(box.minY, yv);
        box.maxY = Math.max(box.maxY, yv);
      }
    }
    return padExtent(box, 0.06);
  }

  function seriesPaths(s, f, ema) {
    const d = (pts) =>
      pts
        .map(
          (p, i) =>
            `${i ? "L" : "M"}${f.sx(p[0]).toFixed(1)},${f.sy(p[1]).toFixed(1)}`,
        )
        .join("");
    const raw =
      ema > 0 && s.raw.length > 1
        ? `<path d="${d(s.raw)}" fill="none" stroke="${s.color}" stroke-opacity="0.22" stroke-width="1"/>`
        : "";
    const dot =
      s.points.length === 1
        ? `<circle cx="${f.sx(s.points[0][0]).toFixed(1)}" cy="${f.sy(s.points[0][1]).toFixed(1)}" r="3" fill="${s.color}"/>`
        : "";
    const stroke = s.dashed
      ? `stroke-width="1.3" stroke-dasharray="5 4"`
      : `stroke-width="1.8"`;
    return `${raw}<path d="${d(s.points)}" fill="none" stroke="${s.color}" ${stroke} stroke-linejoin="round" stroke-linecap="round"/>${dot}`;
  }

  function renderLineChart(container, seriesList, opts = {}) {
    const size = chartSize(container, opts, 560, 220);
    redrawOnResize(container, opts, size.W, (w) =>
      renderLineChart(container, seriesList, { ...opts, width: w }),
    );
    const pad = { top: 10, right: 12, bottom: 32, left: 50 };
    const logY = !!opts.logY;
    const ema = Number(opts.ema || 0);
    const xLabel = opts.xLabel || "step";
    const prepared = prepareSeries(seriesList, logY, ema);
    if (!prepared.length) {
      container.innerHTML = emptyHtml(
        L("暂无可绘制数据点", "No plottable data points yet"),
      );
      return;
    }
    const box = lineExtent(prepared, logY);
    const f = buildFrame(box, size, pad, logY);
    const paths = prepared.map((s) => seriesPaths(s, f, ema)).join("");
    const legend =
      opts.legend === false
        ? ""
        : prepared
            .filter((s) => s.inLegend)
            .map((s) => legendItem(s.color, s.label))
            .join("");
    container.innerHTML = chartShell(
      size,
      `${f.grid}${paths}${crosshairSvg(pad, size.H)}${xLabelSvg(size, pad, xLabel)}`,
      opts,
      legend,
    );

    const geo = { W: size.W, pad, plotW: f.plotW, box, xLabel };
    const lowerBetter = Utils.lowerIsBetter(opts.metricKey);
    attachHover(container, geo, (xVal) =>
      prepared
        .map((s) => ({ s, p: nearest(s.points, xVal) }))
        .sort((a, b) => (lowerBetter ? a.p[1] - b.p[1] : b.p[1] - a.p[1]))
        .slice(0, 10)
        .map(({ s, p }) => tipRow(s.color, s.label, Utils.fmtNum(p[1])))
        .join(""),
    );
    if (opts.onPointClick) {
      const svg = container.querySelector("svg");
      svg.classList.add("clickable");
      svg.addEventListener("click", (ev) =>
        opts.onPointClick(xFromEvent(ev, svg, geo).xVal),
      );
    }
  }

  // ---- Multi-seed band chart ----

  function bandExtent(groups) {
    const box = {
      minX: Infinity,
      maxX: -Infinity,
      minY: Infinity,
      maxY: -Infinity,
    };
    for (const g of groups) {
      for (const b of g.band) {
        box.minX = Math.min(box.minX, b.x);
        box.maxX = Math.max(box.maxX, b.x);
        box.minY = Math.min(box.minY, b.low);
        box.maxY = Math.max(box.maxY, b.high);
      }
    }
    return padExtent(box, 0.06);
  }

  function renderBandChart(container, groups, opts = {}) {
    const size = chartSize(container, opts, 620, 260);
    redrawOnResize(container, opts, size.W, (w) =>
      renderBandChart(container, groups, { ...opts, width: w }),
    );
    const pad = { top: 10, right: 12, bottom: 32, left: 50 };
    const xLabel = opts.xLabel || "env_step";
    const valid = groups
      .filter((g) => (g.band || []).length > 0)
      .map((g, idx) => ({
        ...g,
        color: g.color || PALETTE[idx % PALETTE.length],
      }));
    if (!valid.length) {
      container.innerHTML = emptyHtml(
        L("暂无多 seed 聚合数据", "No multi-seed aggregated data yet"),
      );
      return;
    }
    const box = bandExtent(valid);
    const f = buildFrame(box, size, pad);
    const shapes = valid
      .map((g) => {
        const upper = g.band.map(
          (b) => `${f.sx(b.x).toFixed(1)},${f.sy(b.high).toFixed(1)}`,
        );
        const lower = [...g.band]
          .reverse()
          .map((b) => `${f.sx(b.x).toFixed(1)},${f.sy(b.low).toFixed(1)}`);
        const center = g.band
          .map(
            (b, i) =>
              `${i ? "L" : "M"}${f.sx(b.x).toFixed(1)},${f.sy(b.center).toFixed(1)}`,
          )
          .join("");
        return `<path d="M${upper.join(" L")} L${lower.join(" L")} Z" fill="${g.color}" fill-opacity="0.16"/>
              <path d="${center}" fill="none" stroke="${g.color}" stroke-width="2"/>`;
      })
      .join("");
    const legend = valid
      .map((g) => legendItem(g.color, `${g.group_id} (n=${g.n_seeds})`))
      .join("");
    container.innerHTML = chartShell(
      size,
      `${f.grid}${shapes}${crosshairSvg(pad, size.H)}${xLabelSvg(size, pad, xLabel)}`,
      opts,
      legend,
    );

    attachHover(
      container,
      { W: size.W, pad, plotW: f.plotW, box, xLabel },
      (xVal) =>
        valid
          .map((g) => {
            const b = nearest(g.band, xVal, (p) => p.x);
            return tipRow(
              g.color,
              g.group_id,
              `${Utils.fmtNum(b.center, 2)} [${Utils.fmtNum(b.low, 2)}, ${Utils.fmtNum(b.high, 2)}]`,
            );
          })
          .join(""),
    );
  }

  // ---- Pareto scatter ----

  function paretoFrontier(valid, xLowerBetter, yHigherBetter) {
    const better = (q, p) => {
      const bx = xLowerBetter ? q.x <= p.x : q.x >= p.x;
      const by = yHigherBetter ? q.y >= p.y : q.y <= p.y;
      const strict =
        (xLowerBetter ? q.x < p.x : q.x > p.x) ||
        (yHigherBetter ? q.y > p.y : q.y < p.y);
      return bx && by && strict;
    };
    return valid
      .filter((p) => !valid.some((q) => q !== p && better(q, p)))
      .sort((a, b) => a.x - b.x);
  }

  function paretoBox(valid) {
    const xs = valid.map((p) => p.x);
    const ys = valid.map((p) => p.y);
    const box = {
      minX: Math.min(...xs),
      maxX: Math.max(...xs),
      minY: Math.min(...ys),
      maxY: Math.max(...ys),
    };
    const dx = (box.maxX - box.minX) * 0.1 || Math.abs(box.maxX) * 0.1 || 1;
    const dy = (box.maxY - box.minY) * 0.1 || Math.abs(box.maxY) * 0.1 || 1;
    return {
      minX: box.minX - dx,
      maxX: box.maxX + dx,
      minY: box.minY - dy,
      maxY: box.maxY + dy,
    };
  }

  function renderParetoChart(container, points, opts = {}) {
    const size = chartSize(container, opts, 620, 280);
    redrawOnResize(container, opts, size.W, (w) =>
      renderParetoChart(container, points, { ...opts, width: w }),
    );
    const pad = { top: 12, right: 14, bottom: 34, left: 54 };
    const valid = points.filter(
      (p) => Number.isFinite(p.x) && Number.isFinite(p.y),
    );
    if (!valid.length) {
      container.innerHTML = emptyHtml(
        L(
          "所选两个指标都存在的 run 为 0",
          "No runs contain both selected metrics",
        ),
      );
      return;
    }
    const frontier = paretoFrontier(
      valid,
      opts.xLowerBetter !== false,
      opts.yHigherBetter !== false,
    );
    const box = paretoBox(valid);
    const f = buildFrame(box, size, pad);
    const line =
      frontier.length >= 2
        ? `<path d="${frontier.map((p, i) => `${i ? "L" : "M"}${f.sx(p.x).toFixed(1)},${f.sy(p.y).toFixed(1)}`).join("")}" fill="none" stroke="#10b981" stroke-width="1.6" stroke-dasharray="5 3"/>`
        : "";
    const dots = valid
      .map((p) => {
        const onFront = frontier.includes(p);
        const cx = f.sx(p.x);
        const cy = f.sy(p.y);
        const flip = cx > size.W * 0.68;
        return `<g><title>${Utils.esc(p.label)}: ${fmtAxis(p.x)}, ${fmtAxis(p.y)}</title>
        <circle cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="${onFront ? 5 : 4}" fill="${onFront ? "#10b981" : "#64748b"}" stroke="#fff" stroke-width="1"/>
        <text x="${(flip ? cx - 8 : cx + 8).toFixed(1)}" y="${Math.max(pad.top + 8, cy + 4).toFixed(1)}" text-anchor="${flip ? "end" : "start"}" font-size="10.5" fill="currentColor">${Utils.esc(p.label)}</text>
      </g>`;
      })
      .join("");
    const yAxisLabel = `<text x="${pad.left + 4}" y="${pad.top + 2}" ${TICK} dominant-baseline="hanging">${Utils.esc(opts.yLabel || "")}</text>`;
    const legend = `<span class="legend-item dim">${L(`虚线为 Pareto 前沿（${frontier.length} 个点）`, `Dashed line: Pareto frontier (${frontier.length} pts)`)}</span>`;
    container.innerHTML = chartShell(
      size,
      `${f.grid}${line}${dots}${xLabelSvg(size, pad, opts.xLabel || "")}${yAxisLabel}`,
      opts,
      legend,
    );
  }

  function exportSvg(container, name) {
    const svgEl = container?.querySelector("svg");
    if (!svgEl) return;
    const filename = `${String(name || "chart").replace(/[^a-zA-Z0-9_-]/g, "_")}.svg`;
    const xml = new XMLSerializer().serializeToString(svgEl);
    const blob = new Blob([xml], { type: "image/svg+xml;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    Utils.toast(L(`已导出 ${filename}`, `Exported ${filename}`));
  }

  return {
    renderLineChart,
    renderBandChart,
    renderParetoChart,
    exportSvg,
    PALETTE,
  };
})();
