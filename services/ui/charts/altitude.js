// Altitude and ground speed against time, with the ASMA transit shaded.
//
// Observed points only. Nothing is interpolated across a coverage gap: where
// the aircraft was not seen, the line is not drawn.

import { decimate } from "../lib/format.js";
import { label, root, s, scale, ticks, tip } from "./svg.js";

const W = 1100;
const H = 320;
const PAD = { top: 26, right: 104, bottom: 34, left: 62 };
const INNER_W = W - PAD.left - PAD.right;
const INNER_H = H - PAD.top - PAD.bottom;

const M_TO_FT = 3.28084;
const MS_TO_KT = 1.94384;

const hhmmss = (iso) => String(iso).slice(11, 19);

/**
 * Split a series wherever a sample is missing the plotted field, so the line
 * breaks instead of spanning the hole.
 */
function runs(points, pick) {
  const out = [];
  let current = [];
  for (const p of points) {
    const value = pick(p);
    if (value === null || value === undefined || Number.isNaN(value)) {
      if (current.length) out.push(current);
      current = [];
    } else {
      current.push({ point: p, value });
    }
  }
  if (current.length) out.push(current);
  return out;
}

export function altitudeChart(points, events = [], { maxPoints = 400 } = {}) {
  const series = decimate(points ?? [], "baro_altitude_m", maxPoints);
  const withAlt = series.filter((p) => p.baro_altitude_m !== null && p.baro_altitude_m !== undefined);
  if (withAlt.length < 2) return null;

  const t0 = Date.parse(series[0].event_time);
  const t1 = Date.parse(series[series.length - 1].event_time);
  const alts = withAlt.map((p) => p.baro_altitude_m * M_TO_FT);
  const maxAlt = Math.max(...alts);
  const minAlt = Math.min(0, ...alts);

  const speeds = series
    .map((p) => p.velocity_ms)
    .filter((v) => v !== null && v !== undefined)
    .map((v) => v * MS_TO_KT);
  const maxSpd = speeds.length ? Math.max(...speeds) : 1;

  const x = scale(t0, t1, PAD.left, W - PAD.right);
  const yAlt = scale(minAlt, maxAlt, PAD.top + INNER_H, PAD.top);
  const ySpd = scale(0, maxSpd, PAD.top + INNER_H, PAD.top);
  const at = (p) => x(Date.parse(p.event_time));

  const svg = root(W, H, { label: "Altitude and ground speed" });

  for (const t of ticks(minAlt, maxAlt, 4)) {
    svg.append(
      s("line", {
        x1: PAD.left,
        x2: W - PAD.right,
        y1: yAlt(t),
        y2: yAlt(t),
        stroke: "var(--border)",
      }),
      label(PAD.left - 8, yAlt(t) + 4, Math.round(t).toLocaleString(), {
        "text-anchor": "end",
        fill: "var(--text-muted)",
      })
    );
  }

  // The ASMA transit, shaded between the two real events.
  const entry = events.find((e) => e.event_type === "asma_entry");
  const touchdown = events.find((e) => e.event_type === "touchdown");
  if (entry && touchdown) {
    const xa = x(Date.parse(entry.event_time));
    const xb = x(Date.parse(touchdown.event_time));
    svg.append(
      s("rect", {
        x: Math.min(xa, xb),
        y: PAD.top,
        width: Math.abs(xb - xa),
        height: INNER_H,
        fill: "var(--teal-500)",
        opacity: 0.13,
      }),
      label((xa + xb) / 2, PAD.top + 14, "ASMA transit", {
        "text-anchor": "middle",
        "font-size": 10,
        fill: "var(--teal-600)",
        "font-weight": 600,
      })
    );
  }

  // Ground speed first, so altitude reads on top of it.
  if (speeds.length) {
    for (const run of runs(series, (p) => (p.velocity_ms ?? null) === null ? null : p.velocity_ms * MS_TO_KT)) {
      if (run.length < 2) continue;
      svg.append(
        s("polyline", {
          points: run.map((r) => `${at(r.point).toFixed(1)},${ySpd(r.value).toFixed(1)}`).join(" "),
          fill: "none",
          stroke: "var(--violet-500)",
          "stroke-width": 1.4,
          opacity: 0.85,
        })
      );
    }
    for (const t of ticks(0, maxSpd, 4)) {
      svg.append(
        label(W - PAD.right + 8, ySpd(t) + 4, `${Math.round(t)}`, { fill: "var(--violet-500)" })
      );
    }
  }

  for (const run of runs(series, (p) => (p.baro_altitude_m ?? null) === null ? null : p.baro_altitude_m * M_TO_FT)) {
    if (run.length < 2) continue;
    svg.append(
      s("polyline", {
        points: run.map((r) => `${at(r.point).toFixed(1)},${yAlt(r.value).toFixed(1)}`).join(" "),
        fill: "none",
        stroke: "var(--blue-500)",
        "stroke-width": 2,
        "stroke-linejoin": "round",
      })
    );
  }

  // Event markers, drawn from the stored events only.
  for (const event of events) {
    const ex = x(Date.parse(event.event_time));
    if (!Number.isFinite(ex)) continue;
    const colour = event.event_type === "touchdown" ? "var(--orange-500)" : "var(--teal-600)";
    svg.append(
      s("line", {
        x1: ex,
        x2: ex,
        y1: PAD.top,
        y2: PAD.top + INNER_H,
        stroke: colour,
        "stroke-width": 1.3,
        "stroke-dasharray": "4 4",
      })
    );
    const dot = s("circle", { cx: ex, cy: PAD.top + INNER_H, r: 4, fill: colour });
    tip(dot, `${event.event_type.replace("_", " ")}\n${hhmmss(event.event_time)} UTC`);
    svg.append(dot);
  }

  svg.append(
    label(PAD.left, PAD.top - 8, "Altitude (ft)", { fill: "var(--blue-500)", "font-size": 10 }),
    speeds.length
      ? label(W - PAD.right + 8, PAD.top - 8, "Ground speed (kt)", {
          fill: "var(--violet-500)",
          "font-size": 10,
        })
      : null,
    label(PAD.left, H - 12, hhmmss(series[0].event_time), { fill: "var(--text-muted)" }),
    label(W - PAD.right, H - 12, hhmmss(series[series.length - 1].event_time), {
      "text-anchor": "end",
      fill: "var(--text-muted)",
    })
  );

  return svg;
}
