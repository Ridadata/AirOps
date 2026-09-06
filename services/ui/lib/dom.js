// Minimal DOM helpers, and the one place an absence becomes a node.
//
// No framework: these screens fetch JSON and render tables and charts, which is
// not a state-management problem. See ADR-029/030.

/** querySelector, scoped. */
export const $ = (selector, root = document) => root.querySelector(selector);

/** querySelectorAll as a real array. */
export const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];

/**
 * Build an element.
 *
 * Deliberately has NO innerHTML escape hatch. The previous version carried one
 * with no call site, which is a stored XSS foot-gun waiting for a future author
 * who needs "just a bit of markup". Text goes in as text.
 */
export function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") node.className = value;
    else if (key === "dataset") Object.assign(node.dataset, value);
    else if (key.startsWith("on") && typeof value === "function") {
      node.addEventListener(key.slice(2).toLowerCase(), value);
    } else node.setAttribute(key, value === true ? "" : String(value));
  }
  append(node, children);
  return node;
}

/** Append children, flattening arrays and skipping nullish entries. */
export function append(parent, children) {
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined || child === false) continue;
    parent.append(child?.nodeType ? child : document.createTextNode(String(child)));
  }
  return parent;
}

export const clear = (node) => {
  node.replaceChildren();
  return node;
};

export const text = (value) => document.createTextNode(String(value));

/**
 * Turn a formatted result from `format.js` into a node.
 *
 * THE bridge for the absence rule, and the only thing that attaches the
 * `.absent` class. Every value on every screen goes through here; anything that
 * hand-rolls an em dash renders in body colour and reads like a measurement,
 * which is the exact failure the styling exists to prevent.
 */
export function asNode(result) {
  if (!result || typeof result !== "object") return text(result ?? "");
  return result.absent
    ? el("span", { class: "absent", title: result.title || "not measured" }, result.text)
    : text(result.text);
}

/** A pass/fail/unknown badge. Never colour alone -- each variant has a glyph. */
export function badge(kind, label, title) {
  const glyph = { pass: "✓", fail: "✗", warn: "!", inferred: "◇" }[kind];
  return el(
    "span",
    { class: `badge badge--${kind}`, title },
    glyph ? el("span", { "aria-hidden": "true" }, glyph) : null,
    label
  );
}

/** A labelled key/value row. */
export function row(label, value, opts = {}) {
  return el(
    "div",
    { class: `kv ${opts.class || ""}`.trim() },
    el("span", { class: "kv__k" }, label),
    el("span", { class: "kv__v" }, value)
  );
}

/** Empty / error / loading states, so no screen ever shows blank white space. */
export function stateBlock(kind, title, detail) {
  return el(
    "div",
    { class: `state ${kind === "error" ? "state--error" : ""}`.trim(), role: kind === "error" ? "alert" : null },
    el("div", { class: "state__title" }, title),
    detail ? el("div", { class: "hint" }, detail) : null
  );
}

export const loading = (what = "Loading…") => stateBlock("loading", what);
