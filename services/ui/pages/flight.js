// Flight screen: one reconstructed leg, dark operational theme.

import { altitudeChart } from "../charts/altitude.js";
import { PHASE, flightPath } from "../charts/flightpath.js";
import * as api from "../lib/api.js";
import { asNode, badge, clear, el, loading, stateBlock } from "../lib/dom.js";
import {
  confidenceBand,
  fmtValue,
  minutesValue,
  pctValue,
  secondsValue,
  sectorLabel,
} from "../lib/format.js";
import { icon } from "../lib/icons.js";

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

function kpi({ name, tone, label, value, support }) {
  return el(
    "article",
    { class: "kpi card card--interactive" },
    el("span", { class: `kpi__icon kpi__icon--${tone}` }, icon(name, { size: 20 })),
    el(
      "div",
      { class: "kpi__body" },
      el("div", { class: "label" }, label),
      el("div", { class: "kpi__value" }, el("span", { class: "metric" }, value)),
      support ? el("div", { class: "kpi__support hint" }, support) : null
    )
  );
}

function legSummary(detail) {
  const touchdown = detail.events.find((e) => e.event_type === "touchdown");
  const entry = detail.events.find((e) => e.event_type === "asma_entry");
  const band = confidenceBand(touchdown?.confidence);

  const kv = (k, v) =>
    el("div", { class: "kv" }, el("span", { class: "kv__k" }, k), el("span", { class: "kv__v" }, v));

  return el(
    "section",
    { class: "panel" },
    el("div", { class: "panel__head" }, el("h2", { class: "panel__title" }, icon("database"), "Leg summary")),
    el(
      "div",
      { class: "panel__body" },
      kv("Callsign", detail.callsign || el("span", { class: "absent", title: "no callsign broadcast" }, "—")),
      kv("Aircraft address", el("span", { class: "mono" }, detail.icao24)),
      kv("Arrival airport", detail.ades_icao || el("span", { class: "absent" }, "—")),
      kv(
        "Runway",
        touchdown?.runway_ident
          ? el(
              "span",
              {},
              badge("info", touchdown.runway_ident),
              touchdown.runway_physical ? el("small", { class: "hint" }, ` ${touchdown.runway_physical}`) : null
            )
          : badge("warn", "Abstained", touchdown?.runway_reason || "geometry could not separate candidates")
      ),
      kv("Touchdown method", touchdown?.detection_method || el("span", { class: "absent" }, "—")),
      kv(
        "Touchdown confidence",
        band
          ? el(
              "span",
              {},
              badge(band.kind, band.label, "presentation band over the stored number"),
              el("small", { class: "hint" }, ` ${touchdown.confidence.toFixed(3)}`)
            )
          : el("span", { class: "absent" }, "—")
      ),
      kv("Entry sector", entry ? `${entry.entry_sector} · ${sectorLabel(entry.entry_sector) ?? ""}` : el("span", { class: "absent", title: "no ring crossing observed" }, "—")),
      kv("Observations", `${detail.n_observations.toLocaleString()}`),
      kv("Coverage ratio", asNode(pctValue(detail.coverage_ratio))),
      kv("Largest gap", asNode(secondsValue(detail.max_gap_s))),
      kv("Method version", el("span", { class: "mono" }, detail.provenance.method_versions?.touchdown ?? "—")),
      kv("Leg ID", el("span", { class: "leg-id" }, detail.leg_id))
    )
  );
}

function eventTimeline(detail) {
  // Only stored events. The reference design shows "Passing 5,000 ft" markers;
  // AirOps does not compute those, so inventing them here would be fabricating
  // an operational record.
  const events = [...detail.events].sort(
    (a, b) => Date.parse(a.event_time) - Date.parse(b.event_time)
  );

  const NAMES = { asma_entry: "ASMA entry (40 NM ring)", touchdown: "Touchdown" };
  const COLOURS = { asma_entry: "var(--teal-500)", touchdown: "var(--orange-500)" };

  return el(
    "section",
    { class: "panel" },
    el("div", { class: "panel__head" }, el("h2", { class: "panel__title" }, icon("clock"), "Event timeline")),
    el(
      "div",
      { class: "panel__body" },
      events.length
        ? el(
            "div",
            { class: "timeline-events" },
            ...events.map((e) =>
              el(
                "div",
                { class: "event" },
                el("div", { class: "event__time" }, String(e.event_time).slice(11, 19)),
                el(
                  "div",
                  { class: "event__rail" },
                  el("span", { class: "event__dot", style: `background:${COLOURS[e.event_type] ?? "var(--blue-500)"}` })
                ),
                el(
                  "div",
                  {},
                  el("div", { class: "event__label" }, NAMES[e.event_type] ?? e.event_type),
                  el(
                    "div",
                    { class: "event__detail" },
                    `${e.detection_method ?? "method not recorded"}`,
                    e.time_uncertainty_s !== null && e.time_uncertainty_s !== undefined
                      ? ` · ±${e.time_uncertainty_s.toFixed(1)} s`
                      : "",
                    e.confidence !== null && e.confidence !== undefined
                      ? ` · confidence ${e.confidence.toFixed(2)}`
                      : ""
                  )
                )
              )
            )
          )
        : stateBlock("empty", "No events stored for this leg")
    ),
    el(
      "div",
      { class: "panel__foot hint" },
      "Only events the pipeline computed are listed. Altitude crossings are not inferred."
    )
  );
}

function emptyState(navigate) {
  const input = el("input", {
    type: "text",
    placeholder: "Paste a leg ID (UUID)",
    "aria-label": "Leg ID",
  });
  const go = () => {
    const value = input.value.trim();
    if (UUID.test(value)) navigate("flight", { leg_id: value });
  };
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") go();
  });

  return el(
    "div",
    { class: "panel" },
    el(
      "div",
      { class: "flight-empty" },
      icon("aircraft", { size: 34 }),
      el("div", { class: "state__title" }, "No reconstructed flight selected"),
      el(
        "p",
        { class: "hint" },
        "Choose an arrival from the Airport screen, search for a callsign above, or paste a leg ID."
      ),
      el(
        "div",
        { class: "flight-empty__row" },
        input,
        el("button", { class: "btn", type: "button", onclick: go }, "Open"),
        el(
          "button",
          { class: "btn btn--ghost", type: "button", onclick: () => navigate("airport", {}) },
          "Browse arrivals"
        )
      )
    )
  );
}

export async function render(container, ctx) {
  const { params, navigate, setHero, setProvenance } = ctx;
  const legId = params.leg_id;

  if (!legId || !UUID.test(legId)) {
    setHero({
      eyebrow: "Flight",
      title: "Flight reconstruction",
      lede: "One leg at a time: its inferred events, assigned runway and ASMA transit.",
      image: "flight-hero",
    });
    clear(container).append(emptyState(navigate));
    return;
  }

  clear(container).append(loading("Loading flight…"));

  const first = await api.settle({
    detail: api.flight(legId),
    trajectory: api.trajectory(legId),
  });

  if (!first.detail.ok) {
    setHero({ eyebrow: "Flight", title: "Flight not found", lede: first.detail.error });
    clear(container).append(
      stateBlock("error", "Could not load this leg", first.detail.error),
      emptyState(navigate)
    );
    return;
  }

  const detail = first.detail.value;
  const trajectory = first.trajectory.ok ? first.trajectory.value : { points: [], n_points: 0 };
  const asma = detail.asma;
  const touchdown = detail.events.find((e) => e.event_type === "touchdown");

  // Airport identity and runway geometry, for the hero and the path card.
  const airportIcao = detail.ades_icao || touchdown?.runway_physical ? detail.ades_icao : null;
  const extras = await api.settle({
    airports: api.airports(),
    runways: airportIcao ? api.runways(airportIcao) : Promise.resolve(null),
  });
  const airportMeta = extras.airports.ok
    ? extras.airports.value.find((a) => a.airport_icao === detail.ades_icao)
    : null;

  const day = String(detail.first_seen).slice(0, 10);
  setHero({
    eyebrow: "Arrival reconstruction",
    title: detail.callsign || detail.icao24,
    flag: airportMeta?.flag,
    badges: [badge("info", "Arrival"), badge("inferred", "Reconstructed")],
    meta: [
      airportMeta?.name ?? detail.ades_icao ?? "unknown airport",
      detail.ades_icao ?? "",
      day,
    ].filter(Boolean),
    lede: null,
    image: "flight-hero",
  });

  clear(container).append(
    el(
      "div",
      { class: "kpi-row" },
      kpi({
        name: "clock",
        tone: "teal",
        label: "ASMA transit",
        value: asNode(minutesValue(asma?.transit_s ?? null, { title: asma?.status ?? "no transit" })),
        support: asma?.status === "ok" ? "40 NM ring to touchdown" : (asma?.status ?? "no arrival record"),
      }),
      kpi({
        name: "database",
        tone: "violet",
        label: "Reference transit",
        value: asNode(minutesValue(asma?.reference_s ?? null, { title: "no reference group matched" })),
        support:
          asma?.reference_grouping
            ? `${asma.reference_grouping.replace(/_/g, " ")} · n=${asma.reference_sample_n}${asma.reference_is_fallback ? " · fallback" : ""}`
            : "no reference",
      }),
      kpi({
        name: "trend",
        tone: "blue",
        label: "Additional ASMA",
        value: asNode(minutesValue(asma?.additional_asma_s ?? null, { title: "transit minus reference" })),
        support: "observed transit minus reference",
      }),
      kpi({
        name: "coverage",
        tone: "amber",
        label: "Largest data gap",
        value: asNode(secondsValue(detail.max_gap_s)),
        support: `${detail.n_observations.toLocaleString()} observations · coverage ${pctValue(detail.coverage_ratio).text}`,
      })
    ),

    el(
      "div",
      { class: "split-rail" },
      el(
        "section",
        { class: "panel" },
        el(
          "div",
          { class: "panel__head" },
          el("h2", { class: "panel__title" }, icon("trend"), "Altitude and trajectory"),
          el(
            "div",
            { class: "legend" },
            el("span", { class: "legend__item" }, el("span", { class: "legend__line", style: "--legend-color:var(--blue-500)" }), "Altitude"),
            el("span", { class: "legend__item" }, el("span", { class: "legend__line", style: "--legend-color:var(--violet-500)" }), "Ground speed"),
            el("span", { class: "legend__item" }, el("span", { class: "legend__swatch", style: "background:var(--teal-500);opacity:.35" }), "ASMA transit")
          )
        ),
        el(
          "div",
          { class: "panel__body" },
          el(
            "div",
            { class: "chart" },
            altitudeChart(trajectory.points, detail.events) ??
              stateBlock("empty", "Not enough altitude samples to plot")
          )
        ),
        el(
          "div",
          { class: "panel__foot hint" },
          `Raw observations as received: ${(trajectory.points ?? []).length} samples, no interpolation, ` +
            "line broken at coverage gaps. This is the unfiltered feed, so samples the " +
            "reconstruction's plausibility filter rejects still appear here — they show as " +
            "vertical spikes and were NOT used to compute the events below."
        )
      ),
      el(
        "div",
        { class: "stack" },
        el(
          "section",
          { class: "panel" },
          el(
            "div",
            { class: "panel__head" },
            el("h2", { class: "panel__title" }, icon("map"), "Ground track")
          ),
          el(
            "div",
            { class: "panel__body" },
            airportMeta && trajectory.points?.length
              ? el(
                  "div",
                  { class: "diagram" },
                  flightPath(
                    trajectory.points,
                    detail.events,
                    extras.runways.ok && extras.runways.value ? extras.runways.value.runways : [],
                    {
                      latitude: airportMeta.latitude,
                      longitude: airportMeta.longitude,
                      airport_icao: airportMeta.airport_icao,
                    }
                  ) ?? stateBlock("empty", "Not enough positions to plot")
                )
              : stateBlock("empty", "No positions available")
          ),
          el(
            "div",
            { class: "panel__foot" },
            el(
              "div",
              { class: "legend" },
              ...Object.values(PHASE).map((p) =>
                el(
                  "span",
                  { class: "legend__item" },
                  el("span", { class: "legend__line", style: `--legend-color:${p.colour}` }),
                  p.name
                )
              ),
              el(
                "span",
                { class: "legend__item" },
                el("span", { class: "legend__swatch", style: "background:var(--orange-500)" }),
                "Touchdown"
              )
            )
          )
        )
      )
    ),

    el("div", { class: "split-even" }, legSummary(detail), eventTimeline(detail))
  );

  setProvenance(detail.provenance, `leg ${detail.leg_id.slice(0, 8)}…`);
}
