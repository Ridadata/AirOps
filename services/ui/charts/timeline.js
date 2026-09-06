// Arrivals and additional ASMA time over a day.
//
// Bars are arrivals per 15 minutes; the line is mean additional ASMA time on a
// second axis. THE LINE BREAKS wherever no transit was measured -- joining
// across a gap would assert a trend over quarter hours that were never
// observed, which is the single easiest way for a chart to lie.

import { hhmm, measuredRuns } from "../lib/format.js";
import { label, root, s, scale, ticks, tip } from "./svg.js";

const W = 1180;
const H = 300;
const PAD = { top: 26, right: 96, bottom: 34, left: 52 };

const INNER_W = W - PAD.left - PAD.right;
const INNER_H = H - PAD.top - PAD.bottom;

/**
 * @param intervals  the API's interval array
 * @param onSelect   called with an interval when a bar is activated, so the
 *                   table below can highlight the same quarter hour
 */
export function timelineChart(intervals, { onSelect = null, selectedIndex = null } = {}) {
  if (!intervals.length) return null;

  const maxArrivals = Math.max(...intervals.map((i) => i.arrivals_landed), 1);
  const measured = intervals
    .map((i) => i.mean_additional_asma_s)
    .filter((v) => v !== null && v !== undefined);
  const maxAsma = measured.length ? Math.max(...measured) : 1;
  // Negative additional time is real and common -- about a fifth of arrivals
  // beat their own reference -- so the axis must be able to go below zero.
  const minAsma = measured.length ? Math.min(0, ...measured) : 0;

  const x = (i) => PAD.left + (i / intervals.length) * INNER_W;
  const barW = Math.max(1.5, INNER_W / intervals.length - 1.5);
  const yArr = scale(0, maxArrivals, PAD.top + INNER_H, PAD.top);
  const yAsma = scale(minAsma, maxAsma, PAD.top + INNER_H, PAD.top);

  const svg = root(W, H, { label: "Arrivals and additional ASMA time" });

  // Horizontal gridlines from the arrivals axis, drawn first so data sits above.
  for (const t of ticks(0, maxArrivals, 4)) {
    svg.append(
      s("line", {
        x1: PAD.left,
        x2: W - PAD.right,
        y1: yArr(t),
        y2: yArr(t),
        stroke: "var(--border)",
        "stroke-width": 1,
      }),
      label(PAD.left - 8, yArr(t) + 4, t, { "text-anchor": "end", fill: "var(--text-muted)" })
    );
  }

  // Bars.
  intervals.forEach((iv, i) => {
    const top = yArr(iv.arrivals_landed);
    const bar = s("rect", {
      x: x(i),
      y: top,
      width: barW,
      height: Math.max(0, PAD.top + INNER_H - top),
      rx: 1.5,
      fill: i === selectedIndex ? "var(--blue-500)" : "var(--blue-200)",
      class: "timeline__bar",
      tabindex: onSelect ? "0" : null,
      role: onSelect ? "button" : null,
    });

    const asma =
      iv.mean_additional_asma_s === null || iv.mean_additional_asma_s === undefined
        ? "no transit measured"
        : `${Math.round(iv.mean_additional_asma_s)} s mean additional ASMA`;
    tip(
      bar,
      `${hhmm(iv.interval_start)} UTC\n${iv.arrivals_landed} arrivals` +
        `\n${iv.n_asma_samples} with a transit\n${asma}`
    );

    if (onSelect) {
      bar.addEventListener("click", () => onSelect(iv, i));
      bar.addEventListener("keydown", (e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          onSelect(iv, i);
        }
      });
    }
    svg.append(bar);
  });

  // Zero reference for the ASMA axis, when the series goes negative.
  if (minAsma < 0) {
    svg.append(
      s("line", {
        x1: PAD.left,
        x2: W - PAD.right,
        y1: yAsma(0),
        y2: yAsma(0),
        stroke: "var(--violet-500)",
        "stroke-dasharray": "3 4",
        "stroke-width": 1,
        opacity: 0.55,
      })
    );
  }

  // The line, broken at every gap. `measuredRuns` is the tested helper -- "does
  // the line join across a hole?" is exactly the kind of thing that regresses
  // quietly, so the decision does not live in this file.
  for (const run of measuredRuns(intervals, "mean_additional_asma_s")) {
    const pts = run.map((p) => [x(p.index) + barW / 2, yAsma(p.value)]);
    if (pts.length > 1) {
      svg.append(
        s("polyline", {
          points: pts.map(([px, py]) => `${px.toFixed(1)},${py.toFixed(1)}`).join(" "),
          fill: "none",
          stroke: "var(--violet-600)",
          "stroke-width": 2,
          "stroke-linejoin": "round",
          "stroke-linecap": "round",
        })
      );
    } else {
      // A lone measured interval between two gaps is a point, not a segment.
      svg.append(
        s("circle", { cx: pts[0][0], cy: pts[0][1], r: 2.4, fill: "var(--violet-600)" })
      );
    }
  }

  // Right axis: additional ASMA seconds.
  for (const t of ticks(minAsma, maxAsma, 4)) {
    svg.append(
      label(W - PAD.right + 8, yAsma(t) + 4, `${Math.round(t)}s`, {
        fill: "var(--violet-600)",
      })
    );
  }

  // Time axis: a label every two hours, which is eight intervals.
  intervals.forEach((iv, i) => {
    if (i % 8 !== 0) return;
    svg.append(
      label(x(i) + barW / 2, H - 12, hhmm(iv.interval_start), {
        "text-anchor": "middle",
        fill: "var(--text-muted)",
      })
    );
  });

  svg.append(
    label(PAD.left, PAD.top - 6, "Arrivals", { fill: "var(--text-muted)", "font-size": 10 }),
    label(W - PAD.right + 8, PAD.top - 6, "Additional ASMA (s)", {
      fill: "var(--violet-600)",
      "font-size": 10,
      "text-anchor": "start",
    })
  );

  return svg;
}

/** The legend, including an explicit entry for the break. */
export function timelineLegend(el) {
  const item = (swatch, text) => el("span", { class: "legend__item" }, swatch, text);
  const box = (color) => el("span", { class: "legend__swatch", style: `background:${color}` });
  const line = (color, dashed) =>
    el("span", {
      class: `legend__line${dashed ? " legend__line--dashed" : ""}`,
      style: `--legend-color:${color}`,
    });

  return el(
    "div",
    { class: "legend" },
    item(box("var(--blue-200)"), "Arrivals per 15 min"),
    item(line("var(--violet-600)", false), "Mean additional ASMA"),
    item(line("var(--absent)", true), "Line breaks where no transit was measured")
  );
}
