// The ground track, drawn from real coordinates.
//
// No map tiles, no basemap, no place names -- none of that is available offline
// and inventing coastlines would be worse than omitting them. What is drawn is
// exactly what was observed: the track, the two inferred events, the airport,
// and its runways.
//
// The track is coloured by phase using the REAL event times: en route before
// the ring crossing, ASMA transit between the crossing and touchdown, and the
// final approach as the last stretch before the wheels. Those are boundaries
// the pipeline computed, not visual guesses.

import { decimate } from "../lib/format.js";
import { projectLocalXY } from "./runway-diagram.js";
import { label, root, s, tip } from "./svg.js";

const W = 520;
const H = 420;
const PAD = 30;

export const PHASE = {
  enroute: { colour: "var(--blue-500)", name: "En route" },
  asma: { colour: "var(--teal-500)", name: "ASMA transit" },
  approach: { colour: "var(--violet-500)", name: "Final approach" },
};

// The last stretch before touchdown, shown as the approach. Presentational
// only: the boundary that matters operationally is the ring crossing, which
// comes from the data.
const APPROACH_SECONDS = 240;

function phaseOf(timestamp, entryAt, touchdownAt) {
  if (touchdownAt !== null && timestamp >= touchdownAt - APPROACH_SECONDS * 1000) return "approach";
  if (entryAt !== null && timestamp >= entryAt) return "asma";
  return "enroute";
}

export function flightPath(points, events, runways, airport) {
  const series = decimate(points ?? [], "latitude", 500).filter(
    (p) => p.latitude !== null && p.longitude !== null
  );
  if (series.length < 2 || !airport) return null;

  const refLat = airport.latitude;
  const refLon = airport.longitude;

  const entry = events.find((e) => e.event_type === "asma_entry") ?? null;
  const touchdown = events.find((e) => e.event_type === "touchdown") ?? null;
  const entryAt = entry ? Date.parse(entry.event_time) : null;
  const touchdownAt = touchdown ? Date.parse(touchdown.event_time) : null;

  const projected = series.map((p) => ({
    ...projectLocalXY(p.latitude, p.longitude, refLat, refLon),
    at: Date.parse(p.event_time),
  }));

  const runwayPts = (runways ?? []).flatMap((r) => [
    projectLocalXY(r.le_latitude, r.le_longitude, refLat, refLon),
    projectLocalXY(r.he_latitude, r.he_longitude, refLat, refLon),
  ]);

  const all = [...projected, ...runwayPts, { x: 0, y: 0 }];
  const xs = all.map((p) => p.x);
  const ys = all.map((p) => p.y);
  const spanX = Math.max(...xs) - Math.min(...xs) || 1;
  const spanY = Math.max(...ys) - Math.min(...ys) || 1;
  const k = Math.min((W - PAD * 2) / spanX, (H - PAD * 2) / spanY);
  const midX = (Math.max(...xs) + Math.min(...xs)) / 2;
  const midY = (Math.max(...ys) + Math.min(...ys)) / 2;
  const sx = (p) => W / 2 + (p.x - midX) * k;
  const sy = (p) => H / 2 - (p.y - midY) * k;

  const svg = root(W, H, { label: "Ground track", cls: "diagram__svg" });
  svg.append(s("rect", { x: 0, y: 0, width: W, height: H, fill: "var(--navy-900)", rx: 10 }));

  // Runways, so the track has something real to land on.
  for (const r of runways ?? []) {
    const a = projectLocalXY(r.le_latitude, r.le_longitude, refLat, refLon);
    const b = projectLocalXY(r.he_latitude, r.he_longitude, refLat, refLon);
    svg.append(
      s("line", {
        x1: sx(a),
        y1: sy(a),
        x2: sx(b),
        y2: sy(b),
        stroke: "#7e8ea8",
        "stroke-width": 2.5,
        "stroke-linecap": "round",
        opacity: 0.8,
      })
    );
  }

  // The track, as one polyline per contiguous phase so the colour changes at
  // the real event boundary rather than mid-segment.
  let current = [];
  let currentPhase = null;
  const flush = () => {
    if (current.length > 1) {
      svg.append(
        s("polyline", {
          points: current.map((p) => `${sx(p).toFixed(1)},${sy(p).toFixed(1)}`).join(" "),
          fill: "none",
          stroke: PHASE[currentPhase].colour,
          "stroke-width": 2,
          "stroke-linejoin": "round",
          "stroke-linecap": "round",
        })
      );
    }
    current = [];
  };

  for (const p of projected) {
    const phase = phaseOf(p.at, entryAt, touchdownAt);
    if (phase !== currentPhase) {
      // Carry the boundary point into the next run so the segments meet.
      const last = current[current.length - 1];
      flush();
      currentPhase = phase;
      if (last) current.push(last);
    }
    current.push(p);
  }
  flush();

  // The airport reference point.
  svg.append(
    s("circle", { cx: sx({ x: 0, y: 0 }), cy: sy({ x: 0, y: 0 }), r: 3.5, fill: "#93a2ba" }),
    label(sx({ x: 0, y: 0 }) + 8, sy({ x: 0, y: 0 }) + 4, airport.airport_icao ?? "", {
      "font-size": 10,
      fill: "#93a2ba",
    })
  );

  // Event markers.
  const marker = (event, colour, name) => {
    if (!event || event.latitude === null || event.longitude === null) return;
    const p = projectLocalXY(event.latitude, event.longitude, refLat, refLon);
    const dot = s("circle", { cx: sx(p), cy: sy(p), r: 5, fill: colour, stroke: "#0d1626", "stroke-width": 1.5 });
    tip(dot, `${name}\n${String(event.event_time).slice(11, 19)} UTC`);
    svg.append(dot);
  };
  marker(entry, "var(--teal-500)", "ASMA entry");
  marker(touchdown, "var(--orange-500)", "Touchdown");

  // Scale bar, from the same projection as everything else.
  const barM = 10_000;
  const barPx = barM * k;
  if (barPx > 30 && barPx < W - 90) {
    const y = H - 16;
    svg.append(
      s("line", { x1: 22, y1: y, x2: 22 + barPx, y2: y, stroke: "#93a2ba", "stroke-width": 1.4 }),
      label(22 + barPx / 2, y - 7, "10 km", {
        "text-anchor": "middle",
        "font-size": 10,
        fill: "#93a2ba",
      })
    );
  }

  return svg;
}
