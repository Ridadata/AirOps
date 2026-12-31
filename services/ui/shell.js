// Application shell: navigation, routing, search, hero and provenance chrome.
//
// The banner and the three screen containers live in index.html as static
// markup and are never rendered from here. If this module throws, the page must
// still say that it is showing historical data.

import * as api from "./lib/api.js";
import { $, $$, asNode, clear, el, loading, stateBlock } from "./lib/dom.js";
import { icon } from "./lib/icons.js";

const SCREENS = {
  airport: { label: "Airport", icon: "airport", load: () => import("./pages/airport.js") },
  flight: { label: "Flight", icon: "aircraft", load: () => import("./pages/flight.js") },
  validation: { label: "Validation", icon: "validation", load: () => import("./pages/validation.js") },
};

// Flight is a dark operational view; the other two are light analytics.
const DARK_SCREENS = new Set(["flight"]);

// --- URL state ---------------------------------------------------------------
//
// Query parameters, not path segments. The UI is served by StaticFiles with no
// SPA fallback, so `/ui/flight/<uuid>` would 404 on refresh while
// `?screen=flight&leg_id=<uuid>` survives reload, bookmarking and screenshots.

/** Parse the address bar into `{screen, params}`. Exported for testing. */
export function parseUrl(search) {
  const q = new URLSearchParams(search || "");
  const screen = q.get("screen");
  const params = {};
  for (const [k, v] of q.entries()) if (k !== "screen") params[k] = v;
  return { screen: screen && Object.hasOwn(SCREENS, screen) ? screen : "airport", params };
}

/** Build a query string. Exported for testing. */
export function buildUrl(screen, params = {}) {
  const q = new URLSearchParams({ screen });
  for (const [k, v] of Object.entries(params)) {
    if (v !== null && v !== undefined && v !== "") q.set(k, String(v));
  }
  return `?${q.toString()}`;
}

let current = { screen: null, params: {} };
const lastView = new Map();

function navigate(screen, params = {}, { replace = false } = {}) {
  const url = buildUrl(screen, params);
  if (replace) history.replaceState({}, "", url);
  else history.pushState({}, "", url);
  route();
  window.scrollTo(0, 0);
}

// --- chrome ------------------------------------------------------------------

function setProvenance(provenance, extra = "") {
  const host = $("#provenance");
  if (!host) return;
  if (!provenance) return clear(host);
  const versions = Object.entries(provenance.method_versions || {})
    .map(([k, v]) => `${k}=${v}`)
    .join(" · ");
  const parts = [
    `source: ${provenance.source}`,
    versions ? `methods: ${versions}` : null,
    provenance.reference_corpus_version
      ? `reference corpus: ${provenance.reference_corpus_version}`
      : null,
    extra || null,
    `generated ${String(provenance.generated_at).slice(0, 19)}Z`,
  ].filter(Boolean);
  clear(host).append(el("span", {}, parts.join("  ·  ")));
}

function setHero(spec) {
  const host = $("#hero");
  if (!host) return;
  if (!spec) return clear(host);

  const controls = (spec.controls || []).map((c) =>
    el(
      "label",
      { class: "field" },
      el("span", { class: "label" }, c.label),
      el(
        "select",
        {
          "aria-label": c.label,
          onchange: (e) => c.onChange(e.target.value),
        },
        ...c.options.map(([value, text]) =>
          el("option", { value, selected: value === c.value }, text)
        )
      )
    )
  );

  clear(host).append(
    el("div", { class: "hero__media", id: "hero-media" }),
    el("div", { class: "hero__scrim" }),
    el(
      "div",
      { class: "hero__inner" },
      spec.eyebrow ? el("div", { class: "hero__eyebrow" }, spec.eyebrow) : null,
      el(
        "h1",
        { class: "hero__title" },
        spec.flag ? el("span", { class: "hero__flag", "aria-hidden": "true" }, spec.flag) : null,
        spec.title
      ),
      el("div", { class: "hero__rule" }),
      spec.meta && spec.meta.length
        ? el(
            "div",
            { class: "hero__meta" },
            ...spec.meta.flatMap((m, i) => (i ? [el("span", { class: "dot" }, "·"), m] : [m]))
          )
        : null,
      el(
        "div",
        { class: "hero__badges" },
        // Replaces the full-width alert strip. Same fact, stated once, in the
        // place a reader is already looking rather than shouted above the fold.
        el(
          "span",
          {
            class: "status-pill",
            title:
              "Reconstructed from archived OpenSky ADS-B observations. Not live, not operational.",
          },
          el("span", { class: "status-pill__dot", "aria-hidden": "true" }),
          "Historical OpenSky data"
        ),
        el("span", { class: "status-pill status-pill--muted" }, "Research · non-operational"),
        ...(spec.badges || [])
      ),
      spec.lede ? el("p", { class: "hero__lede" }, spec.lede) : null,
      controls.length ? el("div", { class: "hero__controls" }, ...controls) : null
    )
  );

  applyHeroImage(spec.image);
}

/**
 * Point the hero at a photograph if one has been supplied.
 *
 * Assets are optional by design: the layered gradient below the image is a
 * complete hero on its own, so the page looks finished before any photograph
 * exists and does not break if one is removed. The image is probed rather than
 * set blind, because a 404 background silently leaves the element transparent
 * and there is no error to notice.
 */
function applyHeroImage(base) {
  const host = $("#hero-media");
  if (!host || !base) return;

  // WebP first, JPEG second. Probed rather than set blind: a background that
  // 404s leaves the element silently transparent with no error to notice, and
  // the layered gradient underneath is a complete hero on its own -- so a
  // missing asset degrades to a designed state rather than a broken one.
  const tryNext = (formats) => {
    if (!formats.length) return;
    const [ext, ...rest] = formats;
    const url = `/ui/assets/${base}.${ext}`;
    const probe = new Image();
    probe.onload = () => {
      host.style.backgroundImage = `url("${url}")`;
      host.classList.add("hero__media--photo");
    };
    probe.onerror = () => tryNext(rest);
    probe.src = url;
  };
  tryNext(["webp", "jpg"]);
}

// --- search ------------------------------------------------------------------

function buildSearch() {
  const input = el("input", {
    class: "search__input",
    type: "search",
    placeholder: "Search flights, airports, or legs…",
    "aria-label": "Search flights, airports, or legs",
    autocomplete: "off",
  });
  const results = el("div", { class: "search__results", hidden: true, role: "listbox" });

  let generation = 0;
  const close = () => {
    generation++;
    clearTimeout(timer);
    results.hidden = true;
    clear(results);
  };

  let timer = null;
  input.addEventListener("input", () => {
    close();
    const pending = generation;
    const term = input.value.trim();
    if (term.length < 2) return close();
    timer = setTimeout(async () => {
      try {
        const { hits } = await api.search(term);
        if (pending !== generation) return;
        clear(results);
        if (!hits.length) {
          results.append(el("div", { class: "search__hit" }, el("small", {}, "No matches")));
        } else {
          for (const hit of hits) {
            results.append(
              el(
                "button",
                {
                  class: "search__hit",
                  type: "button",
                  role: "option",
                  onclick: () => {
                    close();
                    input.value = "";
                    navigate(hit.screen, hit.params);
                  },
                },
                el("span", {}, hit.label),
                hit.sublabel ? el("small", {}, hit.sublabel) : null
              )
            );
          }
        }
        results.hidden = false;
      } catch {
        if (pending === generation) close();
      }
    }, 180);
  });

  input.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      close();
      input.blur();
    }
  });
  document.addEventListener("click", (e) => {
    if (!results.contains(e.target) && e.target !== input) close();
  });
  // The reference shows a keyboard hint; it only appears here because it works.
  document.addEventListener("keydown", (e) => {
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
      e.preventDefault();
      input.focus();
      input.select();
    }
  });

  const isMac = navigator.platform?.toUpperCase().includes("MAC");
  return el(
    "div",
    { class: "search" },
    el(
      "div",
      { class: "search__field" },
      icon("search", { size: 16 }),
      input,
      el("kbd", { class: "search__kbd" }, isMac ? "⌘K" : "Ctrl K")
    ),
    results
  );
}

function buildTopbar() {
  const nav = el(
    "nav",
    { class: "nav", "aria-label": "Primary" },
    ...Object.entries(SCREENS).map(([key, def]) =>
      el(
        "button",
        {
          class: "nav__link",
          type: "button",
          dataset: { screen: key },
          "aria-label": def.label,
          onclick: () => navigate(key, lastView.get(key) ?? {}),
        },
        icon(def.icon, { size: 16 }),
        el("span", {}, def.label)
      )
    )
  );

  return el(
    "header",
    { class: "topbar" },
    el(
      "a",
      { class: "brand", href: "?screen=airport", "aria-label": "AirOps — arrival performance intelligence" },
      // The LIGHT lockup: the supplied logo's wordmark is dark navy, which would
      // be all but invisible on this bar. The blue mark is untouched; only the
      // wordmark is repainted, and the antialiasing rides in the alpha channel
      // so nothing is re-rasterised.
      el("img", {
        class: "brand__logo",
        src: "/ui/assets/logo-light.webp",
        alt: "AirOps",
        width: 440,
        height: 107,
        decoding: "async",
      }),
      el("span", { class: "brand__tag" }, "Arrival performance intelligence")
    ),
    nav,
    el("div", { class: "topbar__spacer" }),
    buildSearch()
  );
}

function markActive(screen) {
  for (const button of $$("#topbar-host .nav__link")) {
    const isActive = button.dataset.screen === screen;
    if (isActive) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  }
}

// --- routing -----------------------------------------------------------------

async function route() {
  const { screen, params } = parseUrl(location.search);
  current = { screen, params };
  lastView.set(screen, params);
  const active = current;
  markActive(screen);
  document.body.classList.toggle("theme-dark", DARK_SCREENS.has(screen));

  for (const key of Object.keys(SCREENS)) {
    const section = document.getElementById(`screen-${key}`);
    if (section) section.hidden = key !== screen;
  }

  const host = document.getElementById(`screen-${screen}`);
  if (!host) return;
  clear(host).append(loading());
  setProvenance(null);

  try {
    const module = await SCREENS[screen].load();
    if (current !== active) return;
    // A slower request from an earlier visit must never overwrite a newer view.
    const content = el("div", { class: "route-content" });
    clear(host).append(content);
    const guard = (fn) => (...args) => { if (current === active) fn(...args); };
    await module.render(content, { params, navigate, setHero: guard(setHero), setProvenance: guard(setProvenance) });
  } catch (error) {
    if (current !== active) return;
    setHero(null);
    clear(host).append(
      stateBlock("error", "Something went wrong loading this view", error?.message || String(error))
    );
  }
}

// --- boot --------------------------------------------------------------------

const topbarHost = document.getElementById("topbar-host");
if (topbarHost) topbarHost.append(buildTopbar());

window.addEventListener("popstate", route);
route();
