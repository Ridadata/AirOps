// Shared SVG primitives.
//
// The previous single-file UI carried two identical copies of the `svg()`
// helper. With four charts that would have become four, so it lives here once.

const NS = "http://www.w3.org/2000/svg";

/** Create an SVG element with attributes. */
export function s(tag, attrs = {}, ...children) {
  const node = document.createElementNS(NS, tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === null || value === undefined || value === false) continue;
    node.setAttribute(key, String(value));
  }
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child);
  }
  return node;
}

/** A root <svg> that scales to its container while keeping its aspect ratio. */
export function root(width, height, { label = null, cls = "chart__svg" } = {}) {
  const node = s("svg", {
    viewBox: `0 0 ${width} ${height}`,
    class: cls,
    preserveAspectRatio: "xMidYMid meet",
    role: label ? "img" : "presentation",
  });
  if (label) node.append(s("title", {}, document.createTextNode(label)));
  return node;
}

/** A text label. SVG text needs a child node, not a `text` attribute. */
export function label(x, y, content, attrs = {}) {
  const node = s("text", {
    x,
    y,
    "font-size": 11,
    fill: "currentColor",
    ...attrs,
  });
  node.append(document.createTextNode(String(content)));
  return node;
}

/** A hover tooltip on any shape. Native <title>, so no popup machinery. */
export function tip(node, content) {
  const title = s("title");
  title.append(document.createTextNode(String(content)));
  node.append(title);
  return node;
}

/**
 * "Nice" axis ticks: at most `count` values on a 1/2/5 x 10^n step.
 *
 * Chosen over evenly dividing the range because 0, 250, 500 is readable and
 * 0, 173, 346 is not.
 */
export function ticks(min, max, count = 5) {
  // A degenerate range has one tick: the value itself when it is a real number,
  // and none at all when it is not. Coalescing to zero here would draw an axis
  // labelled 0 for data that had no range to label.
  if (!Number.isFinite(min) || !Number.isFinite(max) || min === max) {
    return Number.isFinite(min) ? [min] : [];
  }
  const raw = (max - min) / Math.max(1, count);
  const magnitude = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 5, 10].map((m) => m * magnitude).find((s_) => s_ >= raw) ?? magnitude * 10;
  const start = Math.ceil(min / step) * step;
  const out = [];
  for (let v = start; v <= max + step * 1e-9; v += step) out.push(Number(v.toFixed(10)));
  return out;
}

/** Linear scale factory. */
export const scale = (d0, d1, r0, r1) => (value) =>
  d1 === d0 ? r0 : r0 + ((value - d0) / (d1 - d0)) * (r1 - r0);
