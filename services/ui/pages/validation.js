// Validation screen: the credibility of the whole project.
//
// Every number here is READ from a stored measurement. Nothing is recomputed in
// the browser, and nothing is presented as externally validated unless an
// outside dataset actually confirmed it.

import * as api from "../lib/api.js";
import { asNode, badge, clear, el, loading, stateBlock } from "../lib/dom.js";
import { fmtValue, tierVerdict } from "../lib/format.js";
import { icon } from "../lib/icons.js";

/** Pull one metric out of a tier by scope. */
const pick = (tier, scope, metric) =>
  tier?.metrics.find((m) => m.scope === scope && m.metric === metric) ?? null;

const value = (m) => (m ? m.value : null);

function kpi({ name, tone, label, value: shown, support, verdict }) {
  return el(
    "article",
    { class: "kpi card card--interactive" },
    el("span", { class: `kpi__icon kpi__icon--${tone}` }, icon(name, { size: 20 })),
    el(
      "div",
      { class: "kpi__body" },
      el("div", { class: "label" }, label),
      el(
        "div",
        { class: "kpi__value" },
        el("span", { class: "metric" }, shown),
        verdict ? verdict : null
      ),
      support ? el("div", { class: "kpi__support hint" }, support) : null
    )
  );
}

/** PASS / FAIL / no-gate, never colour alone. */
function verdictBadge(passed) {
  if (passed === null || passed === undefined) {
    return badge("muted", "No gate", "descriptive metric, not a pre-registered threshold");
  }
  return passed ? badge("pass", "Pass") : badge("fail", "Fail");
}

function airportCards(tierA, tierB1, airports) {
  const codes = [
    ...new Set([
      ...(tierA?.metrics ?? []).map((m) => m.scope),
      ...(tierB1?.metrics ?? []).map((m) => m.scope),
    ]),
  ]
    .filter((s) => s !== "all")
    .sort();

  if (!codes.length) return stateBlock("empty", "No per-airport results stored for this day");

  return el(
    "div",
    { class: "airport-grid" },
    ...codes.map((code) => {
      const meta = airports.find((a) => a.airport_icao === code);
      const median = pick(tierA, code, "median_dt_s");
      const p95 = pick(tierA, code, "p95_abs_dt_s");
      const within = pick(tierA, code, "within_30s_pct");
      const runway = pick(tierA, code, "runway_accuracy_pct");
      const ratio = pick(tierB1, code, "ratio_nm");
      const detected = pick(tierB1, code, "detected");
      const published = pick(tierB1, code, "published_nm");

      // The airport's verdict is the AND of its own gated metrics -- a passing
      // headline must not hide a failing airport.
      const gated = [ratio].filter((m) => m && m.passed !== null && m.passed !== undefined);
      const passed = gated.length ? gated.every((m) => m.passed) : null;

      const kv = (k, v, title) =>
        el(
          "div",
          { class: "kv" },
          el("span", { class: "kv__k", title }, k),
          el("span", { class: "kv__v" }, v)
        );

      // Tier B1's band is [0.85, 1.05]; the bar shows where this airport sits.
      const ratioValue = value(ratio);
      const barPct = ratioValue === null ? 0 : Math.max(0, Math.min(1, ratioValue / 1.2)) * 100;

      return el(
        "article",
        { class: "card card--interactive" },
        el(
          "div",
          { class: "airport-card__head" },
          meta?.flag ? el("span", { "aria-hidden": "true" }, meta.flag) : null,
          el(
            "div",
            {},
            el("div", { class: "airport-card__code" }, code),
            el("div", { class: "airport-card__name" }, meta?.name ?? "")
          ),
          el("div", { style: "margin-left:auto" }, verdictBadge(passed))
        ),
        kv("Matched events", median ? median.n.toLocaleString() : el("span", { class: "absent" }, "—"),
          "matched touchdowns behind this airport's timing figures"),
        kv("Median Δt", asNode(fmtValue(value(median), { digits: 1, suffix: " s" }))),
        kv("P95 |Δt|", asNode(fmtValue(value(p95), { digits: 1, suffix: " s" }))),
        kv("Within 30 s", asNode(fmtValue(value(within), { digits: 1, suffix: "%" }))),
        kv(
          "Runway strip agreement",
          asNode(fmtValue(value(runway), { digits: 1, suffix: "%" })),
          "physical strip only -- runway DIRECTION is not externally validated"
        ),
        kv(
          "Detection ratio",
          ratioValue === null
            ? el("span", { class: "absent" }, "—")
            : el(
                "span",
                {},
                ratioValue.toFixed(3),
                detected && published
                  ? el("small", { class: "hint" }, ` ${detected.value} / ${published.value}`)
                  : null
              )
        ),
        ratioValue === null
          ? null
          : el(
              "div",
              { class: "bar", title: "against the pre-registered band 0.85–1.05" },
              el("span", {
                class: `bar__fill${passed === false ? " bar__fill--fail" : ""}`,
                style: `width:${barPct.toFixed(1)}%`,
              }),
              el("span", { class: "bar__band", style: `left:${(0.85 / 1.2) * 100}%` }),
              el("span", { class: "bar__band", style: `left:${(1.05 / 1.2) * 100}%` })
            )
      );
    })
  );
}

function caveatsPanel(caveats) {
  return el(
    "section",
    { class: "caveats" },
    el(
      "div",
      { class: "caveats__title" },
      icon("warning", { size: 18 }),
      "What these numbers cannot prove"
    ),
    el("ol", {}, ...caveats.map((c) => el("li", {}, c)))
  );
}

/**
 * Externally validated vs internally inferred.
 *
 * The lists are fixed because they are statements about the project's evidence,
 * not about a particular day: touchdown timing and the physical strip were
 * compared against OPDI; ring entry, runway direction and the reference model
 * were not compared against anything.
 */
function provenanceSplit() {
  const item = (text) => el("li", {}, icon("validation", { size: 14 }), el("span", {}, text));
  const item2 = (text) => el("li", {}, icon("info", { size: 14 }), el("span", {}, text));

  return el(
    "section",
    { class: "provenance-split" },
    el(
      "div",
      { class: "prov-col prov-col--validated" },
      el("h3", {}, icon("validation", { size: 16 }), "Externally compared"),
      el("p", { class: "hint" }, "Measured against OPDI or EUROCONTROL published data."),
      el(
        "ul",
        {},
        item("Touchdown timing (Tier A, vs OPDI)"),
        item("Matched event population and its unmatched remainder"),
        item("Physical runway strip"),
        item("Daily arrival counts (Tier B1, vs EUROCONTROL)")
      )
    ),
    el(
      "div",
      { class: "prov-col prov-col--inferred" },
      el("h3", {}, icon("info", { size: 16 }), "Internally inferred"),
      el("p", { class: "hint" }, "Computed by AirOps with no external reference available."),
      el(
        "ul",
        {},
        item2("ASMA ring entry — OPDI carries no distance-ring event"),
        item2("Runway direction — the external label names only the strip"),
        item2("Reference transit model — our own 20th-percentile estimator"),
        item2("Additional ASMA time — inherits both of the above")
      )
    )
  );
}

export async function render(container, ctx) {
  const { params, navigate, setHero, setProvenance } = ctx;

  clear(container).append(loading("Loading validation results…"));

  const data = await api.settle({ summary: api.validation(), airports: api.airports() });
  if (!data.summary.ok) {
    setHero({ eyebrow: "Analytics", title: "Validation", lede: "Measured results. Clear confidence." });
    clear(container).append(stateBlock("error", "Could not load validation results", data.summary.error));
    return;
  }

  const summary = data.summary.value;
  const airports = data.airports.ok ? data.airports.value : [];
  const days = [...new Set(summary.tiers.map((t) => t.day))].sort();
  const day = days.includes(params.day) ? params.day : days[days.length - 1];

  setHero({
    eyebrow: "Analytics",
    title: "Validation",
    lede: "Measured results. Clear confidence. Stored measurements, read — not recomputed here.",
    meta: days.length ? [`${days.length} tier-days stored`] : [],
    image: "validation-hero",
    controls: days.length
      ? [
          {
            label: "Day",
            value: day,
            options: days.map((d) => [d, d]),
            onChange: (v) => navigate("validation", { day: v }),
          },
        ]
      : [],
  });

  if (!summary.tiers.length) {
    clear(container).append(
      caveatsPanel(summary.caveats),
      stateBlock("empty", "No validation results stored", "Run `validate-day3` and `validate-tier-b1`.")
    );
    return;
  }

  const tierA = summary.tiers.find((t) => t.tier === "A" && t.day === day) ?? null;
  const tierB1 = summary.tiers.find((t) => t.tier === "B1" && t.day === day) ?? null;

  const matched = pick(tierA, "all", "matched");
  const eligible = pick(tierA, "all", "opdi_eligible");
  const medianAbs = pick(tierA, "all", "median_abs_dt_s");
  const p95 = pick(tierA, "all", "p95_abs_dt_s");
  const runway = pick(tierA, "all", "runway_accuracy_pct");

  const overall = tierVerdict([...(tierA?.metrics ?? []), ...(tierB1?.metrics ?? [])]);
  const matchRate =
    matched && eligible && eligible.value ? (matched.value / eligible.value) * 100 : null;

  clear(container).append(
    el(
      "div",
      { class: "kpi-row kpi-row--six" },
      kpi({
        name: "validation",
        tone: overall === false ? "amber" : "green",
        label: "Overall status",
        value: overall === null ? "—" : overall ? "PASS" : "FAIL",
        support: `every gated metric on ${day}`,
        verdict: verdictBadge(overall),
      }),
      kpi({
        name: "database",
        tone: "blue",
        label: "Tier A matched",
        value: matched ? matched.value.toLocaleString() : "—",
        support: eligible
          ? `of ${eligible.value.toLocaleString()} eligible${matchRate ? ` · ${matchRate.toFixed(1)}%` : ""}`
          : "no eligible population stored",
      }),
      kpi({
        name: "clock",
        tone: "teal",
        label: "Median |Δt|",
        value: asNode(fmtValue(value(medianAbs), { digits: 1, suffix: " s" })),
        support: "touchdown timing vs OPDI",
      }),
      kpi({
        name: "trend",
        tone: "violet",
        label: "P95 |Δt|",
        value: asNode(fmtValue(value(p95), { digits: 1, suffix: " s" })),
        support: "95th percentile absolute error",
      }),
      kpi({
        name: "runway",
        tone: "blue",
        label: "Runway strip agreement",
        value: asNode(fmtValue(value(runway), { digits: 1, suffix: "%" })),
        support: "physical strip — direction is not validated",
      }),
      kpi({
        name: "coverage",
        tone: tierB1 && tierVerdict(tierB1.metrics) === false ? "amber" : "green",
        label: "Tier B1",
        value: tierB1 ? (tierVerdict(tierB1.metrics) ? "PASS" : "FAIL") : "—",
        support: "arrival counts vs EUROCONTROL",
        verdict: tierB1 ? verdictBadge(tierVerdict(tierB1.metrics)) : null,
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
          el("h2", { class: "panel__title" }, icon("airport"), "Per-airport comparison"),
          el("span", { class: "hint" }, day)
        ),
        el("div", { class: "panel__body" }, airportCards(tierA, tierB1, airports))
      ),
      caveatsPanel(summary.caveats)
    ),

    provenanceSplit(),

    el(
      "section",
      { class: "panel" },
      el(
        "div",
        { class: "panel__head" },
        el("h2", { class: "panel__title" }, icon("database"), "Stored measurements"),
        el("span", { class: "hint" }, `${summary.tiers.length} tier-days`)
      ),
      el(
        "div",
        { class: "panel__body panel__body--flush" },
        el(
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
                ...["Tier", "Day", "Scope", "Metric", "Value", "n", "Gate"].map((h) =>
                  el("th", { scope: "col" }, h)
                )
              )
            ),
            el(
              "tbody",
              {},
              ...summary.tiers.flatMap((t) =>
                t.metrics.map((m) =>
                  el(
                    "tr",
                    {},
                    el("td", {}, t.tier),
                    el("td", {}, String(t.day)),
                    el("td", {}, m.scope),
                    el("td", {}, m.metric),
                    el(
                      "td",
                      {},
                      m.value.toFixed(m.metric.includes("ratio") ? 3 : 1)
                    ),
                    el("td", {}, m.n.toLocaleString()),
                    el(
                      "td",
                      {},
                      m.passed === null || m.passed === undefined
                        ? el("span", { class: "absent", title: "descriptive, not a threshold" }, "—")
                        : badge(m.passed ? "pass" : "fail", m.passed ? "pass" : "fail")
                    )
                  )
                )
              )
            )
          )
        )
      )
    )
  );

  setProvenance(summary.provenance, `${summary.tiers.length} tier-days`);
}
