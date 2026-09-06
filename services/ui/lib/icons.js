// One icon system: inline SVG, single stroke weight, 24x24 grid.
//
// No icon library, no font, no sprite sheet fetched over the network. These are
// line icons at a consistent 1.6 stroke so they read as one set rather than
// three borrowed ones.

const NS = "http://www.w3.org/2000/svg";

// Path data only. Everything else -- size, stroke, colour -- is applied
// uniformly below, which is what keeps the set visually consistent.
const PATHS = {
  aircraft: ["M21 15.5 13.5 13V7.2a1.5 1.5 0 0 0-3 0V13L3 15.5v2l7.5-2.2v3.4L8 20.4V22l4-1.2 4 1.2v-1.6l-2.5-2.1v-3.4L21 17.5Z"],
  airport: ["M3 21h18", "M6 21V10l6-4 6 4v11", "M10 21v-5h4v5", "M12 3v3"],
  runway: ["M7 21 10 3", "M17 21 14 3", "M12 7v2", "M12 12v2", "M12 17v2"],
  weather: ["M17 17a4 4 0 0 0-.9-7.9A6 6 0 0 0 4.6 11 3.5 3.5 0 0 0 5.5 18H17Z"],
  clock: ["M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18Z", "M12 7v5l3.2 1.9"],
  coverage: ["M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18Z", "M12 12 8.5 8.5", "M12 3v9h9"],
  database: ["M12 8c4.4 0 8-1.1 8-2.5S16.4 3 12 3 4 4.1 4 5.5 7.6 8 12 8Z", "M20 5.5v13c0 1.4-3.6 2.5-8 2.5s-8-1.1-8-2.5v-13", "M20 12c0 1.4-3.6 2.5-8 2.5S4 13.4 4 12"],
  validation: ["M12 21s7-3.2 7-8.6V5.7L12 3 5 5.7v6.7C5 17.8 12 21 12 21Z", "M9 12.2l2.1 2.1L15.2 10"],
  warning: ["M12 3.8 2.7 19.2h18.6L12 3.8Z", "M12 10v4", "M12 17.2v.1"],
  calendar: ["M4 6.5h16v14H4z", "M4 10.5h16", "M8 3.5v4", "M16 3.5v4"],
  search: ["M11 18a7 7 0 1 0 0-14 7 7 0 0 0 0 14Z", "M20 20l-4-4"],
  map: ["M3 6.5 9 4l6 2.5L21 4v13.5L15 20l-6-2.5L3 20V6.5Z", "M9 4v13.5", "M15 6.5V20"],
  info: ["M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18Z", "M12 11v5", "M12 7.8v.1"],
  gauge: ["M20 16a8 8 0 1 0-16 0", "M12 16l4.2-4.6"],
  trend: ["M3 17l5.5-5.5 3.5 3.5L21 6", "M15 6h6v6"],
  wind: ["M3 8h9a3 3 0 1 0-3-3", "M3 12h13a3 3 0 1 1-3 3", "M3 16h7a2.5 2.5 0 1 1-2.5 2.5"],
  eye: ["M2.5 12S6 5.5 12 5.5 21.5 12 21.5 12 18 18.5 12 18.5 2.5 12 2.5 12Z", "M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6Z"],
  cloud: ["M17.5 18a4.5 4.5 0 0 0-.6-8.96A6.5 6.5 0 0 0 4.6 11 3.5 3.5 0 0 0 5.5 18h12Z"],
  gauge2: ["M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18Z", "M12 12l3-3", "M12 12v.01"],
  arrowRight: ["M5 12h14", "M13 6l6 6-6 6"],
  arrowLeft: ["M19 12H5", "M11 18l-6-6 6-6"],
  scale: ["M12 3v18", "M5 8h14", "M5 8 2.5 14h5L5 8Z", "M19 8l-2.5 6h5L19 8Z"],
  layers: ["M12 3 3 7.5l9 4.5 9-4.5L12 3Z", "M3 12.5 12 17l9-4.5", "M3 17 12 21.5 21 17"],
};

/**
 * An inline icon.
 *
 * `aria-hidden` by default: these sit beside their own text label, and a
 * screen reader announcing "aircraft graphic" before every heading is noise.
 * Pass a `title` for the icon-only case, where it becomes the accessible name.
 */
export function icon(name, { size = 18, stroke = 1.6, title = null, cls = "" } = {}) {
  const svg = document.createElementNS(NS, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("width", String(size));
  svg.setAttribute("height", String(size));
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", String(stroke));
  svg.setAttribute("stroke-linecap", "round");
  svg.setAttribute("stroke-linejoin", "round");
  if (cls) svg.setAttribute("class", cls);

  if (title) {
    svg.setAttribute("role", "img");
    const node = document.createElementNS(NS, "title");
    node.textContent = title;
    svg.append(node);
  } else {
    svg.setAttribute("aria-hidden", "true");
  }

  for (const d of PATHS[name] || PATHS.info) {
    const path = document.createElementNS(NS, "path");
    path.setAttribute("d", d);
    svg.append(path);
  }
  return svg;
}

/**
 * The AirOps mark: a swept wing rising through a flight path.
 *
 * Geometric and simple on purpose -- it has to stay legible at 30 px in the
 * header, which rules out anything with fine detail.
 */
export function brandMark(size = 30) {
  const svg = document.createElementNS(NS, "svg");
  svg.setAttribute("viewBox", "0 0 32 32");
  svg.setAttribute("width", String(size));
  svg.setAttribute("height", String(size));
  svg.setAttribute("role", "img");
  svg.setAttribute("aria-label", "AirOps");

  const bg = document.createElementNS(NS, "rect");
  bg.setAttribute("width", "32");
  bg.setAttribute("height", "32");
  bg.setAttribute("rx", "8");
  bg.setAttribute("fill", "#1a56db");
  svg.append(bg);

  const wing = document.createElementNS(NS, "path");
  wing.setAttribute("d", "M7 21.5 24.5 8.5l-4.2 12.2-4.6-2.1-3.4 4.6-1.4-3.6-3.9 1.9Z");
  wing.setAttribute("fill", "#fff");
  wing.setAttribute("fill-opacity", "0.95");
  svg.append(wing);

  const path = document.createElementNS(NS, "path");
  path.setAttribute("d", "M6.5 25.5c6-1.2 12.4-4.6 19-11");
  path.setAttribute("stroke", "#8ec2ff");
  path.setAttribute("stroke-width", "1.6");
  path.setAttribute("stroke-linecap", "round");
  path.setAttribute("stroke-dasharray", "2.5 3");
  path.setAttribute("fill", "none");
  svg.append(path);

  return svg;
}
