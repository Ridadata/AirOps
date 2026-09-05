import { ABSENT, fmtValue, hhmm, measuredRuns, pctValue, weatherCells } from "/ui/format.js";

// AirOps operator UI. Three read-only screens over the read API.
//
// No framework, no bundler, no CDN -- see ADR-029. The screens fetch JSON and
// render tables and two hand-drawn SVG charts; there is no state to manage that
// would justify a dependency.
//
// THE ONE RULE THAT MATTERS HERE: absent is not zero. Every number goes through
// `fmt()`, which returns an em dash in a distinct colour when the value is
// null. Nothing in this file writes `|| 0` or `?? 0`, because that is exactly
// how a gap in the data becomes a confident operational claim on a screen.

const $ = (sel, root = document) => root.querySelector(sel);
const el = (tag, attrs = {}, ...kids) => {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined) continue;
    if (k === "class") node.className = v;
    else if (k === "html") node.innerHTML = v;
    else node.setAttribute(k, v);
  }
  for (const kid of kids.flat()) {
    if (kid === null || kid === undefined) continue;
    node.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
  }
  return node;
};

// --- the absence rule --------------------------------------------------------
//
// The rules themselves live in format.js so they can be tested without a DOM.
// These wrappers only turn a formatted result into a node, and give an absent
// value its own class so it is visibly not a measurement.

const asNode = (r) =>
  r.absent ? el("span", { class: "absent", title: r.title }, r.text) : document.createTextNode(r.text);

const fmt = (value, opts) => asNode(fmtValue(value, opts));
const pct = (value, digits = 1) => asNode(pctValue(value, digits));

async function api(path) {
  const response = await fetch(path);
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new Error(body.detail || `${response.status} ${response.statusText}`);
  }
  return response.json();
}

function showError(target, err) {
  target.replaceChildren(
    el("div", { class: "error" }, `Could not load: ${err.message}`)
  );
}

function provenanceFooter(p, extra = "") {
  if (!p) return;
  const versions = Object.entries(p.method_versions || {})
    .map(([k, v]) => `${k}=${v}`)
    .join(" · ");
  $("#provenance").replaceChildren(
    document.createTextNode(
      `source: ${p.source}` +
        (versions ? ` · methods: ${versions}` : "") +
        (p.reference_corpus_version ? ` · reference corpus: ${p.reference_corpus_version}` : "") +
        (extra ? ` · ${extra}` : "") +
        ` · generated ${String(p.generated_at).slice(0, 19)}Z`
    )
  );
}

// --- charts, drawn by hand ---------------------------------------------------

/**
 * Bars for arrivals, a line for additional ASMA time.
 *
 * Intervals with no additional-ASMA figure leave a BREAK in the line rather
 * than being joined through: connecting across them would draw a trend over
 * quarter hours where nothing was measured.
 */
function timelineChart(intervals) {
  const W = 1100, H = 220, PAD = { l: 46, r: 46, t: 12, b: 26 };
  const iw = W - PAD.l - PAD.r, ih = H - PAD.t - PAD.b;
  if (!intervals.length) return el("p", { class: "hint" }, "No intervals to plot.");

  const maxArr = Math.max(...intervals.map((i) => i.arrivals_landed), 1);
  const asma = intervals.map((i) => i.mean_additional_asma_s).filter((v) => v !== null);
  const maxAsma = asma.length ? Math.max(...asma) : 1;
  const minAsma = asma.length ? Math.min(0, Math.min(...asma)) : 0;
  const span = maxAsma - minAsma || 1;

  const x = (i) => PAD.l + (i / intervals.length) * iw;
  const bw = Math.max(1, iw / intervals.length - 1);
  const yArr = (v) => PAD.t + ih - (v / maxArr) * ih;
  const yAsma = (v) => PAD.t + ih - ((v - minAsma) / span) * ih;

  const svg = (tag, attrs) => {
    const n = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
    return n;
  };

  const root = svg("svg", { viewBox: `0 0 ${W} ${H}`, role: "img" });
  root.append(svg("line", { x1: PAD.l, y1: PAD.t + ih, x2: W - PAD.r, y2: PAD.t + ih, stroke: "#d7dbe0" }));

  intervals.forEach((iv, i) => {
    const bar = svg("rect", {
      x: x(i), y: yArr(iv.arrivals_landed), width: bw,
      height: PAD.t + ih - yArr(iv.arrivals_landed), fill: "#c7d2fe",
    });
    // Element.append() returns undefined, so the title has to be built first
    // and appended after -- chaining off the return value throws.
    const tip = svg("title", {});
    tip.textContent =
      `${hhmm(iv.interval_start)} — ${iv.arrivals_landed} arrivals, ` +
      `${iv.n_asma_samples} with a transit`;
    bar.append(tip);
    root.append(bar);
  });

  // Break the line wherever the measurement is absent. The runs come from a
  // tested helper rather than an inline loop, because "does the line join
  // across a hole?" is exactly the kind of thing that quietly regresses.
  for (const run of measuredRuns(intervals)) {
    const pts = run.map((p) => [x(p.index) + bw / 2, yAsma(p.value)]);
    if (pts.length > 1) {
      root.append(svg("polyline", {
        points: pts.map(([px, py]) => `${px},${py}`).join(" "),
        fill: "none", stroke: "#1d4ed8", "stroke-width": 1.8,
      }));
    } else {
      root.append(svg("circle", { cx: pts[0][0], cy: pts[0][1], r: 2, fill: "#1d4ed8" }));
    }
  }

  // Zero line for the ASMA axis: negative additional time is real and common.
  if (minAsma < 0) {
    root.append(svg("line", {
      x1: PAD.l, y1: yAsma(0), x2: W - PAD.r, y2: yAsma(0),
      stroke: "#94a3b8", "stroke-dasharray": "3 3",
    }));
  }

  const label = (x_, y_, text, anchor, fill) => {
    const t = svg("text", { x: x_, y: y_, "text-anchor": anchor, "font-size": 11, fill });
    t.textContent = text;
    return t;
  };
  root.append(label(PAD.l - 6, PAD.t + 8, String(maxArr), "end", "#6b7280"));
  root.append(label(PAD.l - 6, PAD.t + ih, "0", "end", "#6b7280"));
  root.append(label(W - PAD.r + 6, PAD.t + 8, `${maxAsma.toFixed(0)}s`, "start", "#1d4ed8"));
  root.append(label(W - PAD.r + 6, PAD.t + ih, `${minAsma.toFixed(0)}s`, "start", "#1d4ed8"));
  root.append(label(PAD.l, H - 6, hhmm(intervals[0].interval_start), "start", "#6b7280"));
  root.append(label(W - PAD.r, H - 6, hhmm(intervals.at(-1).interval_start), "end", "#6b7280"));

  return el("div", { class: "chart" }, root);
}

/** Altitude against time, with observed points only. */
function altitudeChart(points) {
  const W = 1100, H = 180, PAD = { l: 52, r: 16, t: 10, b: 22 };
  const iw = W - PAD.l - PAD.r, ih = H - PAD.t - PAD.b;
  const withAlt = points.filter((p) => p.baro_altitude_m !== null);
  if (withAlt.length < 2) return el("p", { class: "hint" }, "Not enough altitude samples to plot.");

  const t0 = Date.parse(points[0].event_time);
  const t1 = Date.parse(points.at(-1).event_time);
  const maxAlt = Math.max(...withAlt.map((p) => p.baro_altitude_m));
  const minAlt = Math.min(...withAlt.map((p) => p.baro_altitude_m));
  const span = maxAlt - minAlt || 1;

  const svg = (tag, attrs) => {
    const n = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
    return n;
  };
  const x = (p) => PAD.l + ((Date.parse(p.event_time) - t0) / (t1 - t0 || 1)) * iw;
  const y = (v) => PAD.t + ih - ((v - minAlt) / span) * ih;

  const root = svg("svg", { viewBox: `0 0 ${W} ${H}`, role: "img" });
  root.append(svg("polyline", {
    points: withAlt.map((p) => `${x(p)},${y(p.baro_altitude_m)}`).join(" "),
    fill: "none", stroke: "#1d4ed8", "stroke-width": 1.6,
  }));
  const t = svg("text", { x: PAD.l - 6, y: PAD.t + 8, "text-anchor": "end", "font-size": 11, fill: "#6b7280" });
  t.textContent = `${maxAlt.toFixed(0)} m`;
  root.append(t);
  return el("div", { class: "chart" }, root);
}

// --- screen 1: airport -------------------------------------------------------

const airportScreen = {
  root: () => $("#screen-airport"),

  async mount() {
    const root = this.root();
    root.replaceChildren(
      el("h2", {}, "Airport arrival timeline"),
      el("p", { class: "hint" },
        "15-minute intervals. Additional ASMA time is observed transit minus an " +
        "unimpeded reference for the arrival's own entry sector and runway."),
      el("div", { class: "controls", id: "airport-controls" }),
      el("div", { id: "airport-body" })
    );
    const airports = await api("/v1/airports");
    const withData = airports.filter((a) => a.days_available.length);
    const select = el("select", { id: "sel-airport" },
      ...withData.map((a) => el("option", { value: a.airport_icao }, a.airport_icao)));
    const days = el("select", { id: "sel-day" });

    const fillDays = () => {
      const chosen = withData.find((a) => a.airport_icao === select.value);
      days.replaceChildren(...chosen.days_available.map((d) => el("option", { value: d }, d)));
      // Default to the day the project has validated most heavily.
      if (chosen.days_available.includes("2022-06-27")) days.value = "2022-06-27";
    };
    fillDays();

    const load = async () => {
      const body = $("#airport-body");
      body.replaceChildren(el("p", { class: "hint" }, "Loading…"));
      try {
        this.render(body, await api(`/v1/airports/${select.value}/intervals?day=${days.value}`));
      } catch (err) {
        showError(body, err);
      }
    };
    select.onchange = async () => { fillDays(); await load(); };
    days.onchange = load;

    $("#airport-controls").replaceChildren(
      el("label", {}, "Airport", select),
      el("label", {}, "Day", days)
    );
    await load();
  },

  render(body, data) {
    const t = data.totals;
    const noWeather = t.intervals_without_weather;

    const cards = el("div", { class: "cards" },
      el("div", { class: "card" },
        el("div", { class: "k" }, "Arrivals detected"),
        el("div", { class: "v" }, String(t.arrivals_landed)),
        el("div", { class: "n" }, `${t.intervals_present} intervals`)),
      el("div", { class: "card" },
        el("div", { class: "k" }, "ASMA coverage"),
        el("div", { class: "v" }, pct(t.asma_coverage)),
        el("div", { class: "n" }, `${t.n_asma_samples} of ${t.arrivals_landed} with a transit`)),
      el("div", { class: "card" },
        el("div", { class: "k" }, "Intervals w/o weather"),
        el("div", { class: "v" }, String(noWeather)),
        el("div", { class: "n" }, noWeather ? "shown as absent, not as clear" : "all matched"))
    );

    const rows = data.intervals.map((iv) => {
      const cells = weatherCells(iv.weather);
      return el("tr", {},
        el("td", {}, hhmm(iv.interval_start)),
        el("td", {}, String(iv.arrivals_landed)),
        el("td", {}, String(iv.n_asma_samples)),
        el("td", {}, fmt(iv.mean_additional_asma_s, { digits: 0, suffix: " s",
          title: "no arrival here produced a usable transit" })),
        el("td", {}, fmt(iv.p90_additional_asma_s, { digits: 0, suffix: " s", title: "no samples" })),
        el("td", {}, pct(iv.asma_coverage, 0)),
        el("td", {}, iv.n_fallback_reference
          ? el("span", { class: "pill warn", title: "scored against the coarsest reference grouping" },
              String(iv.n_fallback_reference))
          : fmt(0, { digits: 0 })),
        el("td", {}, asNode(cells.visibility)),
        el("td", {}, asNode(cells.ceiling)),
        el("td", {}, asNode(cells.wind)),
        el("td", {}, asNode(cells.age))
      );
    });

    body.replaceChildren(
      cards,
      timelineChart(data.intervals),
      el("p", { class: "hint" },
        "Bars are arrivals; the line is mean additional ASMA time. The line BREAKS " +
        "where no transit was measured rather than joining across it."),
      el("h3", {}, "Intervals"),
      el("div", { class: "scroll" },
        el("table", {},
          el("thead", {}, el("tr", {},
            ...["Time", "Arrivals", "Samples", "Mean add.", "p90 add.", "Coverage",
                "Fallback ref", "Visibility", "Ceiling", "Wind", "METAR age"]
              .map((h) => el("th", {}, h)))),
          el("tbody", {}, ...rows)))
    );
    provenanceFooter(data.provenance, `${data.airport_icao} ${data.day}`);
  },
};

// --- screen 2: flight --------------------------------------------------------

const flightScreen = {
  root: () => $("#screen-flight"),

  async mount() {
    const root = this.root();
    root.replaceChildren(
      el("h2", {}, "Flight detail"),
      el("p", { class: "hint" },
        "One reconstructed leg: its inferred events, the runway it was assigned " +
        "(or an explicit abstention), and its ASMA transit."),
      el("div", { class: "controls" },
        el("label", {}, "Leg id (UUID)",
          el("input", { id: "leg-input", placeholder: "paste a leg id, or pick one below" })),
        el("label", {}, " ", el("button", { id: "leg-go", class: "pill none" }, "Load"))),
      el("div", { id: "flight-body" })
    );
    $("#leg-go").onclick = () => this.load($("#leg-input").value.trim());
    $("#leg-input").onkeydown = (e) => { if (e.key === "Enter") $("#leg-go").click(); };
    await this.suggest();
  },

  async suggest() {
    // Offer real leg ids rather than expecting one to be typed from nowhere.
    const body = $("#flight-body");
    try {
      const data = await api("/v1/airports/EHAM/intervals?day=2022-06-27");
      body.replaceChildren(el("p", { class: "hint" },
        `Pick a leg from the Airport screen, or load one directly. ` +
        `${data.totals.arrivals_landed} arrivals are available for EHAM on 2022-06-27.`));
    } catch (err) {
      showError(body, err);
    }
  },

  async load(legId) {
    const body = $("#flight-body");
    if (!legId) return;
    body.replaceChildren(el("p", { class: "hint" }, "Loading…"));
    try {
      const [detail, traj] = await Promise.all([
        api(`/v1/flights/${legId}`),
        api(`/v1/flights/${legId}/trajectory`),
      ]);
      this.render(body, detail, traj);
    } catch (err) {
      showError(body, err);
    }
  },

  render(body, d, traj) {
    const a = d.asma;
    const cards = el("div", { class: "cards" },
      el("div", { class: "card" },
        el("div", { class: "k" }, "Aircraft"),
        el("div", { class: "v" }, d.icao24),
        el("div", { class: "n" }, d.callsign || "no callsign")),
      el("div", { class: "card" },
        el("div", { class: "k" }, "Observations"),
        el("div", { class: "v" }, String(d.n_observations)),
        el("div", { class: "n" }, `max gap ${d.max_gap_s ?? ABSENT} s`)),
      el("div", { class: "card" },
        el("div", { class: "k" }, "Coverage"),
        el("div", { class: "v" }, pct(d.coverage_ratio)),
        el("div", { class: "n" }, "observed / expected samples")),
      el("div", { class: "card" },
        el("div", { class: "k" }, "ASMA transit"),
        el("div", { class: "v" }, a ? fmt(a.transit_s, { digits: 0, suffix: " s",
          title: `no transit: ${a.status}` }) : el("span", { class: "absent" }, ABSENT)),
        el("div", { class: "n" }, a ? a.status : "no arrival record")),
      el("div", { class: "card" },
        el("div", { class: "k" }, "Additional ASMA"),
        el("div", { class: "v" }, a ? fmt(a.additional_asma_s, { digits: 0, suffix: " s",
          title: "no reference or no transit" }) : el("span", { class: "absent" }, ABSENT)),
        el("div", { class: "n" }, a && a.reference_s !== null
          ? `ref ${a.reference_s.toFixed(0)} s, n=${a.reference_sample_n}` + (a.reference_is_fallback ? " (fallback)" : "")
          : "no reference"))
    );

    const events = d.events.map((e) => el("tr", {},
      el("td", {}, e.event_type),
      el("td", {}, String(e.event_time).slice(11, 19)),
      el("td", {}, fmt(e.time_uncertainty_s, { digits: 1, suffix: " s" })),
      el("td", {}, e.detection_method || ABSENT),
      el("td", {}, fmt(e.confidence, { digits: 2 })),
      el("td", {}, e.runway_ident
        ? e.runway_ident
        : el("span", { class: "absent", title: `abstained: ${e.runway_reason || "no reason recorded"}` },
            "abstained")),
      el("td", {}, e.entry_sector === null ? ABSENT : String(e.entry_sector))
    ));

    body.replaceChildren(
      cards,
      el("h3", {}, "Inferred events"),
      el("table", {},
        el("thead", {}, el("tr", {},
          ...["Event", "Time (UTC)", "Uncertainty", "Method", "Confidence", "Runway", "Sector"]
            .map((h) => el("th", {}, h)))),
        el("tbody", {}, ...events)),
      el("h3", {}, `Altitude (${traj.n_points} observed points)`),
      altitudeChart(traj.points),
      el("p", { class: "hint" },
        `Observed positions only, with no interpolation. Largest gap in this leg: ` +
        `${traj.max_gap_s ?? ABSENT} s.`)
    );
    provenanceFooter(d.provenance, `leg ${d.leg_id}`);
  },
};

// --- screen 3: validation ----------------------------------------------------

const validationScreen = {
  root: () => $("#screen-validation"),

  async mount() {
    const body = this.root();
    body.replaceChildren(el("p", { class: "hint" }, "Loading…"));
    try {
      this.render(body, await api("/v1/validation/summary"));
    } catch (err) {
      showError(body, err);
    }
  },

  render(body, data) {
    const tierBlocks = data.tiers.map((t) => {
      const gate = t.gate_passed === null
        ? el("span", { class: "pill none", title: "no pre-registered criterion in this tier" }, "no gate")
        : el("span", { class: "pill " + (t.gate_passed ? "pass" : "fail") },
            t.gate_passed ? "PASS" : "FAIL");

      const pooled = t.metrics.filter((m) => m.scope === "all");
      const perAirport = t.metrics.filter((m) => m.scope !== "all");
      const airports = [...new Set(perAirport.map((m) => m.scope))].sort();
      const metrics = [...new Set(perAirport.map((m) => m.metric))];
      const lookup = new Map(perAirport.map((m) => [`${m.scope}|${m.metric}`, m]));

      return el("div", {},
        el("h3", {}, `Tier ${t.tier} — ${t.day} `, gate),
        el("p", { class: "hint" }, `method ${t.method_version} · computed ${String(t.computed_at).slice(0, 19)}Z`),
        el("table", {},
          el("thead", {}, el("tr", {}, el("th", {}, "Metric"), el("th", {}, "Value"), el("th", {}, "n"), el("th", {}, "Gate"))),
          el("tbody", {}, ...pooled.map((m) => el("tr", {},
            el("td", {}, m.metric),
            el("td", {}, fmt(m.value, { digits: m.metric.includes("ratio") || m.metric.includes("pct") ? 3 : 1 })),
            el("td", {}, String(m.n)),
            el("td", {}, m.passed === null
              ? el("span", { class: "absent", title: "descriptive metric, not a threshold" }, ABSENT)
              : el("span", { class: "pill " + (m.passed ? "pass" : "fail") }, m.passed ? "pass" : "fail")))))),
        airports.length
          ? el("div", { class: "scroll" },
              el("table", {},
                el("thead", {}, el("tr", {}, el("th", {}, "Airport"),
                  ...metrics.map((m) => el("th", {}, m)))),
                el("tbody", {}, ...airports.map((ap) => el("tr", {},
                  el("td", {}, ap),
                  ...metrics.map((metric) => {
                    const m = lookup.get(`${ap}|${metric}`);
                    if (!m) return el("td", {}, el("span", { class: "absent", title: "not reported" }, ABSENT));
                    const value = fmt(m.value, { digits: metric.includes("ratio") ? 3 : 1 });
                    return el("td", {}, m.passed === false
                      ? el("span", { class: "pill fail" }, value)
                      : value);
                  }))))))
          : null
      );
    });

    body.replaceChildren(
      el("h2", {}, "Validation"),
      el("p", { class: "hint" },
        "Results are READ from stored measurements, not recomputed here. " +
        "A tier passes only if every gated metric in it passes."),
      el("div", { class: "caveats" },
        el("strong", {}, "What these numbers cannot prove"),
        el("ul", {}, ...data.caveats.map((c) => el("li", {}, c)))),
      ...tierBlocks
    );
    provenanceFooter(data.provenance, `${data.tiers.length} tier-days`);
  },
};

// --- routing -----------------------------------------------------------------

const SCREENS = { airport: airportScreen, flight: flightScreen, validation: validationScreen };

async function show(name) {
  for (const [key, screen] of Object.entries(SCREENS)) {
    screen.root().hidden = key !== name;
  }
  for (const btn of document.querySelectorAll("#tabs button")) {
    btn.classList.toggle("active", btn.dataset.screen === name);
  }
  $("#provenance").replaceChildren();
  try {
    await SCREENS[name].mount();
  } catch (err) {
    showError(SCREENS[name].root(), err);
  }
}

document.querySelectorAll("#tabs button").forEach((btn) => {
  btn.onclick = () => show(btn.dataset.screen);
});

show("airport");
