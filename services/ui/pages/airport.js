// Airport screen: a day of arrivals, what it cost, and under what weather.

import { filterArrivals } from "../lib/arrivals.js";
import { runwayDiagram } from "../charts/runway-diagram.js";
import { timelineChart, timelineLegend } from "../charts/timeline.js";
import * as api from "../lib/api.js";
import { $, asNode, badge, clear, el, loading, stateBlock } from "../lib/dom.js";
import {
  ABSENT,
  deltaValue,
  fmtValue,
  hhmm,
  pctValue,
  secondsValue,
  weatherCells,
} from "../lib/format.js";
import { icon } from "../lib/icons.js";

const DEFAULT_DAY = "2022-06-27";

/** KPI card: icon, label, value, supporting line, and a REAL delta or none. */
function kpi({ name, tone, label: caption, value, support, delta }) {
  return el(
    "article",
    { class: "kpi card card--interactive" },
    el("span", { class: `kpi__icon kpi__icon--${tone}` }, icon(name, { size: 20 })),
    el(
      "div",
      { class: "kpi__body" },
      el("div", { class: "label" }, caption),
      el(
        "div",
        { class: "kpi__value" },
        el("span", { class: "metric" }, value),
        delta
          ? el("span", { class: `delta delta--${delta.tone}`, title: delta.title }, delta.text)
          : null
      ),
      support ? el("div", { class: "kpi__support hint" }, support) : null
    )
  );
}

function weatherPanel(interval) {
  if (!interval) {
    return el(
      "section",
      { class: "panel" },
      el("div", { class: "panel__head" }, el("h2", { class: "panel__title" }, icon("weather"), "Weather")),
      stateBlock("empty", "No interval selected", "Pick a bar in the chart or a row in the table.")
    );
  }

  const w = interval.weather;
  const cells = weatherCells(w);
  const line = (iconName, name, cell, extra) =>
    el(
      "div",
      { class: "wx__row" },
      el("span", { class: "wx__label" }, icon(iconName, { size: 15 }), name),
      el("span", { class: "wx__value" }, asNode(cell), extra ? el("small", {}, extra) : null)
    );

  const windExtra =
    w.matched && w.wind_dir_deg !== null && w.wind_dir_deg !== undefined
      ? `from ${String(w.wind_dir_deg).padStart(3, "0")}°`
      : null;

  return el(
    "section",
    { class: "panel" },
    el(
      "div",
      { class: "panel__head" },
      el("h2", { class: "panel__title" }, icon("weather"), "Weather"),
      el("span", { class: "hint" }, `${hhmm(interval.interval_start)} UTC`)
    ),
    el(
      "div",
      { class: "panel__body" },
      w.matched
        ? null
        : el(
            "p",
            { class: "wx__none" },
            badge("warn", "No report"),
            " No METAR at or before this interval within the staleness bound."
          ),
      el(
        "div",
        { class: "wx" },
        line("eye", "Visibility", cells.visibility, w.matched && w.is_cavok ? "CAVOK (≥10 km)" : null),
        line("wind", "Wind", cells.wind, windExtra),
        line("cloud", "Ceiling", cells.ceiling, w.matched && w.ceiling_ft === null ? "none reported" : null),
        line("gauge", "QNH", asNodeSafe(w.matched ? fmtValue(w.qnh_hpa, { digits: 0, suffix: " hPa" }) : null)),
        line("clock", "METAR age", cells.age, null)
      ),
      w.matched && w.significant_wx
        ? el("p", { class: "hint wx__wx" }, `Significant weather: ${w.significant_wx}`)
        : null
    )
  );
}

// Weather fields that only exist when a report matched still have to render an
// absence rather than nothing, so the row keeps its shape.
function asNodeSafe(cell) {
  return cell ? cell : { text: ABSENT, absent: true, title: "no METAR matched" };
}

function intervalsTable(intervals, { onSelect, selectedIndex }) {
  const head = [
    "Time (UTC)",
    "Arrivals",
    "Samples",
    "Mean add.",
    "P90 add.",
    "Coverage",
    "Fallback ref",
    "Visibility",
    "Ceiling",
    "Wind",
    "METAR age",
  ];

  const rows = intervals.map((iv, index) => {
    const cells = weatherCells(iv.weather);
    const coverage = pctValue(iv.asma_coverage, 0);
    const tr = el(
      "tr",
      {
        class: `is-clickable${index === selectedIndex ? " is-selected" : ""}`,
        tabindex: "0",
        onclick: () => onSelect(iv, index),
        onkeydown: (e) => {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            onSelect(iv, index);
          }
        },
      },
      el("td", {}, hhmm(iv.interval_start)),
      el("td", {}, String(iv.arrivals_landed)),
      el("td", {}, String(iv.n_asma_samples)),
      el(
        "td",
        {},
        asNode(
          secondsValue(iv.mean_additional_asma_s, {
            title: "no arrival in this interval produced a usable transit",
          })
        )
      ),
      el("td", {}, asNode(secondsValue(iv.p90_additional_asma_s, { title: "no samples" }))),
      el(
        "td",
        {},
        iv.asma_coverage >= 1
          ? el("span", { class: "pill pill--good" }, coverage.text)
          : iv.asma_coverage > 0
            ? el("span", { class: "pill pill--partial" }, coverage.text)
            : el("span", { class: "pill pill--none" }, coverage.text)
      ),
      el(
        "td",
        {},
        iv.n_fallback_reference
          ? el(
              "span",
              { class: "pill pill--warn", title: "scored against the coarsest reference grouping" },
              String(iv.n_fallback_reference)
            )
          : "0"
      ),
      el("td", {}, asNode(cells.visibility)),
      el("td", {}, asNode(cells.ceiling)),
      el("td", {}, asNode(cells.wind)),
      el("td", {}, asNode(cells.age))
    );
    return tr;
  });

  return el(
    "div",
    { class: "table-wrap" },
    el(
      "table",
      { class: "data" },
      el("thead", {}, el("tr", {}, ...head.map((h) => el("th", { scope: "col" }, h)))),
      el("tbody", {}, ...rows)
    )
  );
}

function arrivalsTable(list, onOpenFlight) {
  if (!list || !list.arrivals.length) {
    return stateBlock("empty", "No arrivals detected", "No reconstructed arrivals are available for this day.");
  }
  const rows = list.arrivals.map((a) =>
    el(
      "tr",
      {
        class: "is-clickable",
        tabindex: "0",
        onclick: () => onOpenFlight(a.leg_id),
        onkeydown: (e) => {
          if (e.key === "Enter") onOpenFlight(a.leg_id);
        },
      },
      el("td", {}, String(a.touchdown_time).slice(11, 19)),
      el("td", {}, el("strong", {}, a.callsign || a.icao24)),
      el(
        "td",
        {},
        a.runway_ident
          ? a.runway_ident
          : el(
              "span",
              { class: "absent", title: `abstained: ${a.runway_reason || "no reason recorded"}` },
              "abstained"
            )
      ),
      el("td", {}, asNode(secondsValue(a.transit_s, { title: a.asma_status || "no transit" }))),
      el(
        "td",
        {},
        asNode(secondsValue(a.additional_asma_s, { title: a.asma_status || "no reference" }))
      ),
      el("td", {}, asNode(fmtValue(a.confidence, { digits: 2 }))),
      el("td", {}, el("span", { class: "linkish" }, "Open", icon("arrowRight", { size: 14 })))
    )
  );

  return el(
    "div",
    { class: "table-wrap" },
    el(
      "table",
      { class: "data" },
      el(
        "thead",
        {},
        el(
          "tr",
          {},
          ...["Touchdown", "Callsign", "Runway", "Transit", "Additional", "Confidence", ""].map((h) =>
            el("th", { scope: "col" }, h)
          )
        )
      ),
      el("tbody", {}, ...rows)
    )
  );
}

export async function render(container, ctx) {
  const { params, navigate, setHero } = ctx;

  const airportsList = await api.airports();
  const withData = airportsList.filter((a) => a.days_available.length);
  if (!withData.length) {
    clear(container).append(
      stateBlock("empty", "No airport data loaded", "Build the airport mart with dbt. See docs/runbooks/local-replay.md.")
    );
    return;
  }

  const icao = withData.some((a) => a.airport_icao === params.airport)
    ? params.airport
    : withData[0].airport_icao;
  const meta = withData.find((a) => a.airport_icao === icao);
  const days = meta.days_available;
  const day = days.includes(params.day) ? params.day : days.includes(DEFAULT_DAY) ? DEFAULT_DAY : days[days.length - 1];

  // The previous corpus day, when one exists. Mondays only, so this is a week
  // earlier -- the label says the date rather than implying "yesterday".
  const previousDay = days[days.indexOf(day) - 1] ?? null;

  setHero({
    eyebrow: meta.iata ? `${meta.iata} · ${meta.municipality ?? ""}`.trim() : "Airport",
    title: `${icao} — ${meta.name ?? icao}`,
    flag: meta.flag,
    // Just the day. The provenance that used to live here is now carried by
    // the hero status pill, and stating it twice in adjacent lines read as a
    // stutter rather than as emphasis.
    meta: [day],
    lede: "Reconstructed arrival performance from open ADS-B.",
    image: "airport-hero",
    controls: [
      {
        label: "Airport",
        value: icao,
        options: withData.map((a) => [a.airport_icao, `${a.airport_icao} — ${a.name ?? ""}`.trim()]),
        onChange: (v) => navigate("airport", { airport: v, day }),
      },
      {
        label: "Day",
        value: day,
        options: days.map((d) => [d, d]),
        onChange: (v) => navigate("airport", { airport: icao, day: v }),
      },
    ],
  });

  clear(container).append(loading("Loading arrival timeline…"));

  const data = await api.settle({
    timeline: api.intervals(icao, day),
    previous: previousDay ? api.intervals(icao, previousDay) : Promise.resolve(null),
    arrivals: api.arrivals(icao, day, 2000),
    runways: api.runways(icao),
  });

  if (!data.timeline.ok) {
    clear(container).append(stateBlock("error", "Could not load the timeline", data.timeline.error));
    return;
  }

  const timeline = data.timeline.value;
  const prev = data.previous.ok ? data.previous.value : null;
  const intervals = timeline.intervals;

  if (!intervals.length) {
    clear(container).append(
      stateBlock("empty", `No arrivals reconstructed for ${icao} on ${day}`, "Try another day.")
    );
    ctx.setProvenance(timeline.provenance, `${icao} ${day}`);
    return;
  }

  const totals = timeline.totals;
  const peak = intervals.reduce(
    (best, iv) =>
      iv.p90_additional_asma_s !== null && (best === null || iv.p90_additional_asma_s > best)
        ? iv.p90_additional_asma_s
        : best,
    null
  );
  const prevPeak = prev
    ? prev.intervals.reduce(
        (best, iv) =>
          iv.p90_additional_asma_s !== null && (best === null || iv.p90_additional_asma_s > best)
            ? iv.p90_additional_asma_s
            : best,
        null
      )
    : null;

  // Selection is shared between the chart and both tables.
  let selectedIndex = intervals.findIndex((iv) => iv.n_asma_samples > 0);
  if (selectedIndex < 0) selectedIndex = 0;

  const chartHost = el("div", { class: "chart" });
  const weatherHost = el("div", {});
  const tableHost = el("div", {});

  const list = data.arrivals.value;
  const arrivalRows = list?.arrivals ?? [];
  const filter = el("input", { type: "search", placeholder: "Callsign or ICAO24", "aria-label": "Filter arrivals" });
  const runways = [...new Set(arrivalRows.map((row) => row.runway_ident).filter(Boolean))].sort();
  const runway = el("select", { "aria-label": "Filter by runway" },
    el("option", { value: "" }, "All runways"),
    runways.map((r) => el("option", { value: r }, r)),
    el("option", { value: "unknown" }, "Unassigned")
  );
  const within = el("input", { type: "checkbox" });
  const intervalLabel = el("span", {});
  const count = el("span", { class: "hint", role: "status" });
  const arrivalsHost = el("div", {});
  function refreshArrivals() {
    if (!list) return;
    const start = intervals[selectedIndex].interval_start;
    intervalLabel.textContent = hhmm(start) + " UTC only (15 min)";
    const matches = filterArrivals(arrivalRows, filter.value, runway.value, within.checked ? start : null);
    count.textContent = matches.length + " of " + list.returned + (list.truncated ? " loaded · truncated" : " arrivals");
    clear(arrivalsHost).append(matches.length || !arrivalRows.length
      ? arrivalsTable({ arrivals: matches }, (legId) => navigate("flight", { leg_id: legId }))
      : stateBlock("empty", "No matching flights", "Try a different callsign, runway or interval."));
  }
  filter.addEventListener("input", refreshArrivals);
  runway.addEventListener("change", refreshArrivals);
  within.addEventListener("change", refreshArrivals);
  const toolbar = el("div", { class: "arrival-tools" }, filter, runway,
    el("label", {}, within, intervalLabel),
    el("button", { type: "button", class: "btn btn--ghost", onclick: () => {
      filter.value = runway.value = "";
      within.checked = false;
      refreshArrivals();
    } }, "Reset"), count);

  const paint = () => {
    refreshArrivals();
    clear(chartHost).append(
      timelineChart(intervals, { onSelect: select, selectedIndex }) ??
        stateBlock("empty", "Nothing to plot")
    );
    clear(weatherHost).append(weatherPanel(intervals[selectedIndex]));
    clear(tableHost).append(intervalsTable(intervals, { onSelect: select, selectedIndex }));
  };
  const select = (_iv, index) => {
    selectedIndex = index;
    const previous = tableHost.querySelector(".table-wrap");
    const position = previous && { top: previous.scrollTop, left: previous.scrollLeft };
    paint();
    if (position) tableHost.querySelector(".table-wrap")?.scrollTo(position);
  };

  const deltaOpts = previousDay ? { label: previousDay } : {};

  clear(container).append(
    el(
      "div",
      { class: "kpi-row" },
      kpi({
        name: "aircraft",
        tone: "blue",
        label: "Arrivals detected",
        value: totals.arrivals_landed.toLocaleString(),
        support: `${totals.intervals_present} intervals with traffic`,
        delta: prev ? deltaValue(totals.arrivals_landed, prev.totals.arrivals_landed, deltaOpts) : null,
      }),
      kpi({
        name: "coverage",
        tone: "teal",
        label: "ASMA coverage",
        value: pctValue(totals.asma_coverage).text,
        support: `${totals.n_asma_samples} of ${totals.arrivals_landed} with a transit`,
        delta: prev
          ? deltaValue(totals.asma_coverage, prev.totals.asma_coverage, {
              ...deltaOpts,
              pp: true,
              higherIsBetter: true,
            })
          : null,
      }),
      kpi({
        name: "cloud",
        tone: "amber",
        label: "Intervals without weather",
        value: String(totals.intervals_without_weather),
        support: totals.intervals_without_weather
          ? "shown as absent, never as clear"
          : "every interval matched a report",
        // More intervals without weather is worse.
        delta: prev
          ? deltaValue(totals.intervals_without_weather, prev.totals.intervals_without_weather, {
              ...deltaOpts,
              higherIsBetter: false,
            })
          : null,
      }),
      kpi({
        name: "clock",
        tone: "violet",
        label: "Peak additional ASMA",
        value: asNode(secondsValue(peak, { title: "no interval produced a transit" })),
        support: "highest 15-minute p90",
        // A higher peak additional ASMA is a worse day, not a better one.
        delta: prev ? deltaValue(peak, prevPeak, { ...deltaOpts, higherIsBetter: false }) : null,
      })
    ),

    el(
      "div",
      { class: "split-main" },
      el(
        "section",
        { class: "panel" },
        el(
          "div",
          { class: "panel__head" },
          el("h2", { class: "panel__title" }, icon("trend"), "Arrivals and additional ASMA time"),
          timelineLegend(el)
        ),
        el("div", { class: "panel__body" }, chartHost)
      ),
      el(
        "div",
        { class: "stack" },
        weatherHost,
        el(
          "section",
          { class: "panel" },
          el(
            "div",
            { class: "panel__head" },
            el("h2", { class: "panel__title" }, icon("runway"), "Airport layout"),
            el("span", { class: "hint" }, "to scale")
          ),
          el(
            "div",
            { class: "panel__body" },
            data.runways.ok && data.runways.value.runways.length
              ? el("div", { class: "diagram" }, runwayDiagram(data.runways.value))
              : stateBlock("empty", "No runway geometry", data.runways.error ?? "")
          ),
          data.runways.ok
            ? el(
                "div",
                { class: "panel__foot hint" },
                `Geometry from ${data.runways.value.provenance.source}, not the warehouse.`
              )
            : null
        )
      )
    ),

    el(
      "section",
      { class: "panel" },
      el(
        "div",
        { class: "panel__head" },
        el("h2", { class: "panel__title" }, icon("clock"), "15-minute intervals"),
        el("span", { class: "hint" }, "Select a row to load its weather")
      ),
      el("div", { class: "panel__body panel__body--flush" }, tableHost)
    ),

    el(
      "section",
      { class: "panel" },
      el(
        "div",
        { class: "panel__head" },
        el("h2", { class: "panel__title" }, icon("aircraft"), "Arrivals"),
        el(
          "span",
          { class: "hint" },
          data.arrivals.ok
            ? "Select a flight to inspect its approach"
            : ""
        )
      ),
      el(
        "div",
        { class: "panel__body panel__body--flush" },
        data.arrivals.ok
          ? [toolbar, arrivalsHost]
          : stateBlock("error", "Could not load arrivals", data.arrivals.error)
      )
    )
  );

  paint();
  ctx.setProvenance(timeline.provenance, `${icao} · ${day}`);
}
