// Airport layout, drawn from real runway geometry.
//
// This is NOT a map and does not pretend to be one. There are no tiles, no
// satellite imagery and no invented ground detail -- only the runway thresholds
// the reference snapshot actually publishes, projected to scale. A stylised
// diagram that is correct is worth more than a photorealistic one that is
// decorative.

import { label, root, s, tip } from "./svg.js";

const W = 420;
const H = 300;
const PAD = 34;

/**
 * Equirectangular projection about the airport reference point.
 *
 * The same approximation `airops.core.runway.local_xy_m` uses on the Python
 * side: over a few kilometres at these latitudes the error is far below the
 * width of the runway being drawn, and it keeps the maths inspectable.
 *
 * Exported for testing -- a projection nobody can check is a projection nobody
 * should trust.
 */
export function projectLocalXY(lat, lon, refLat, refLon) {
  // Deliberately the same constant and the same form as
  // `airops.core.geodesy.EARTH_RADIUS_M` / `core.runway.local_xy_m`. An earlier
  // version used a 111,320 m-per-degree shorthand, which is 0.11% off the
  // radians-times-earth-radius the pipeline uses -- about 7 m across an
  // airport. A cross-language test compares the two on every real runway
  // threshold, and it caught exactly that divergence.
  const EARTH_RADIUS_M = 6_371_000;
  const rad = Math.PI / 180;
  return {
    x: (lon - refLon) * rad * Math.cos(refLat * rad) * EARTH_RADIUS_M,
    y: (lat - refLat) * rad * EARTH_RADIUS_M,
  };
}

/**
 * Fit projected metres into the viewport, preserving aspect ratio.
 *
 * Uniform scaling matters here: stretching one axis would change the angles
 * between runways, which is the one thing this diagram exists to show.
 */
export function fitScale(points, width = W, height = H, pad = PAD) {
  if (!points.length) return { scale: 1, ox: width / 2, oy: height / 2 };
  const xs = points.map((p) => p.x);
  const ys = points.map((p) => p.y);
  const spanX = Math.max(...xs) - Math.min(...xs) || 1;
  const spanY = Math.max(...ys) - Math.min(...ys) || 1;
  const scale = Math.min((width - pad * 2) / spanX, (height - pad * 2) / spanY);
  const midX = (Math.max(...xs) + Math.min(...xs)) / 2;
  const midY = (Math.max(...ys) + Math.min(...ys)) / 2;
  return { scale, ox: width / 2 - midX * scale, oy: height / 2 + midY * scale };
}

export function runwayDiagram(payload, { activeRunways = new Set() } = {}) {
  const runways = payload?.runways ?? [];
  if (!runways.length) return null;

  const refLat = payload.latitude;
  const refLon = payload.longitude;

  const projected = runways.map((r) => ({
    runway: r,
    le: projectLocalXY(r.le_latitude, r.le_longitude, refLat, refLon),
    he: projectLocalXY(r.he_latitude, r.he_longitude, refLat, refLon),
  }));

  const { scale, ox, oy } = fitScale(projected.flatMap((p) => [p.le, p.he]));
  // Screen y grows downward while northing grows upward, hence the negation.
  const sx = (p) => ox + p.x * scale;
  const sy = (p) => oy - p.y * scale;

  const svg = root(W, H, { label: `${payload.airport_icao} runway layout`, cls: "diagram__svg" });
  svg.append(s("rect", { x: 0, y: 0, width: W, height: H, fill: "var(--navy-900)", rx: 10 }));

  for (const { runway, le, he } of projected) {
    const isActive = activeRunways.has(runway.physical_ident);
    const stroke = isActive ? "var(--blue-400)" : "#7e8ea8";

    // The strip itself, drawn with a rounded cap so it reads as pavement.
    const strip = s("line", {
      x1: sx(le),
      y1: sy(le),
      x2: sx(he),
      y2: sy(he),
      stroke,
      "stroke-width": isActive ? 7 : 5.5,
      "stroke-linecap": "round",
      opacity: isActive ? 1 : 0.72,
    });
    tip(
      strip,
      `${runway.physical_ident}\n${Math.round(runway.length_m).toLocaleString()} m` +
        `\nheadings ${Math.round(runway.le_heading_deg)}° / ${Math.round(runway.he_heading_deg)}°`
    );
    svg.append(strip);

    // Centreline dashes, purely to make the strip legible at this size.
    svg.append(
      s("line", {
        x1: sx(le),
        y1: sy(le),
        x2: sx(he),
        y2: sy(he),
        stroke: "var(--navy-900)",
        "stroke-width": 1,
        "stroke-dasharray": "4 6",
        opacity: 0.7,
      })
    );

    // Both idents, offset outward from their own threshold.
    const place = (point, other, ident) => {
      const dx = sx(point) - sx(other);
      const dy = sy(point) - sy(other);
      const len = Math.hypot(dx, dy) || 1;
      svg.append(
        label(sx(point) + (dx / len) * 13, sy(point) + (dy / len) * 13 + 3.5, ident, {
          "text-anchor": "middle",
          "font-size": 10,
          "font-weight": 600,
          fill: isActive ? "var(--blue-200)" : "#93a2ba",
        })
      );
    };
    place(le, he, runway.le_ident);
    place(he, le, runway.he_ident);
  }

  // North arrow.
  svg.append(
    s("line", { x1: W - 24, y1: 40, x2: W - 24, y2: 20, stroke: "#93a2ba", "stroke-width": 1.4 }),
    s("path", { d: `M${W - 24} 16 l4 7 h-8 Z`, fill: "#93a2ba" }),
    label(W - 24, 52, "N", { "text-anchor": "middle", "font-size": 10, fill: "#93a2ba" })
  );

  // Scale bar: a real distance, derived from the same projection as the strips.
  const barMetres = 1000;
  const barPx = barMetres * scale;
  if (barPx > 24 && barPx < W - 80) {
    const y = H - 18;
    svg.append(
      s("line", { x1: 24, y1: y, x2: 24 + barPx, y2: y, stroke: "#93a2ba", "stroke-width": 1.4 }),
      s("line", { x1: 24, y1: y - 4, x2: 24, y2: y + 4, stroke: "#93a2ba", "stroke-width": 1.4 }),
      s("line", {
        x1: 24 + barPx,
        y1: y - 4,
        x2: 24 + barPx,
        y2: y + 4,
        stroke: "#93a2ba",
        "stroke-width": 1.4,
      }),
      label(24 + barPx / 2, y - 8, "1 km", {
        "text-anchor": "middle",
        "font-size": 10,
        fill: "#93a2ba",
      })
    );
  }

  return svg;
}
