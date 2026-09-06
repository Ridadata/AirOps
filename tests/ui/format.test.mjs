// UI display semantics. Run with node's built-in test runner -- no npm, no
// package.json, no dependency to install.
//
// These check the one rule that makes the screens safe to read: a measurement
// that was not taken must never render as a number. Everything else on the UI
// is layout; this is correctness.

import { strict as assert } from "node:assert";
import { test } from "node:test";

import {
  ABSENT,
  fmtValue,
  measuredRuns,
  pctValue,
  tierVerdict,
  weatherCells,
} from "../../services/ui/lib/format.js";

// --- absence is not zero -----------------------------------------------------

test("null renders as an em dash, not 0", () => {
  const r = fmtValue(null, { suffix: " s" });
  assert.equal(r.text, ABSENT);
  assert.equal(r.absent, true);
  assert.notEqual(r.text, "0 s");
});

test("undefined renders as absent", () => {
  assert.equal(fmtValue(undefined).absent, true);
});

test("NaN renders as absent rather than the string NaN", () => {
  const r = fmtValue(Number.NaN);
  assert.equal(r.absent, true);
  assert.equal(r.text, ABSENT);
});

test("a real zero survives", () => {
  // The mirror of the rule. An arrival exactly at its reference time is 0 s of
  // additional delay, and the UI has to be able to say so.
  const r = fmtValue(0, { suffix: " s" });
  assert.equal(r.text, "0 s");
  assert.equal(r.absent, false);
});

test("a negative value survives", () => {
  // About a fifth of arrivals beat their own reference by construction.
  assert.equal(fmtValue(-124.9, { digits: 0, suffix: " s" }).text, "-125 s");
});

test("absent values carry an explanation", () => {
  assert.ok(fmtValue(null, { title: "no arrival produced a transit" }).title);
});

// --- coverage ----------------------------------------------------------------

test("a null ratio is absent, not 100%", () => {
  const r = pctValue(null);
  assert.equal(r.absent, true);
  assert.match(r.title, /denominator/);
});

test("zero coverage renders as 0%, not as absent", () => {
  // An interval where arrivals landed but none produced a transit genuinely
  // has zero coverage. That is a measurement, not a gap.
  const r = pctValue(0);
  assert.equal(r.text, "0.0%");
  assert.equal(r.absent, false);
});

test("full coverage renders as 100%", () => {
  assert.equal(pctValue(1).text, "100.0%");
});

// --- weather -----------------------------------------------------------------

test("unmatched weather blanks every field", () => {
  // An unmatched ASOF join carries column DEFAULTS. Trusting them once produced
  // a METAR age of 1.66 billion seconds and a visibility of 0 m.
  const cells = weatherCells({
    matched: false,
    visibility_m: 0,
    ceiling_ft: 0,
    wind_speed_kt: 0,
    metar_age_s: 1655684100,
  });
  for (const cell of Object.values(cells)) {
    assert.equal(cell.absent, true, "every weather cell must be absent");
    assert.equal(cell.text, ABSENT);
  }
});

test("zero visibility shows as fog when the report matched", () => {
  const cells = weatherCells({ matched: true, visibility_m: 0, metar_age_s: 300 });
  assert.equal(cells.visibility.text, "0 m");
  assert.equal(cells.visibility.absent, false);
});

test("a missing ceiling in a matched report is absent, not zero", () => {
  // No ceiling means clear sky. A ceiling of 0 ft means the airport is closed.
  const cells = weatherCells({ matched: true, visibility_m: 9999, ceiling_ft: null });
  assert.equal(cells.ceiling.absent, true);
});

test("missing weather object is treated as unmatched", () => {
  assert.equal(weatherCells(null).visibility.absent, true);
});

// --- the chart must not join across holes ------------------------------------

test("the line breaks where no measurement exists", () => {
  const intervals = [
    { mean_additional_asma_s: 10 },
    { mean_additional_asma_s: 20 },
    { mean_additional_asma_s: null },
    { mean_additional_asma_s: 40 },
  ];
  const runs = measuredRuns(intervals);
  assert.equal(runs.length, 2, "a gap must split the line into two runs");
  assert.deepEqual(runs[0].map((p) => p.index), [0, 1]);
  assert.deepEqual(runs[1].map((p) => p.index), [3]);
});

test("a fully measured series is one unbroken run", () => {
  const runs = measuredRuns([{ mean_additional_asma_s: 1 }, { mean_additional_asma_s: 2 }]);
  assert.equal(runs.length, 1);
});

test("a series with no measurements draws nothing", () => {
  assert.deepEqual(measuredRuns([{ mean_additional_asma_s: null }]), []);
});

test("runs keep their original index so the x position stays correct", () => {
  // If a run reindexed from zero, the surviving segment would slide left and
  // sit over the wrong time of day.
  const runs = measuredRuns([
    { mean_additional_asma_s: null },
    { mean_additional_asma_s: null },
    { mean_additional_asma_s: 7 },
  ]);
  assert.equal(runs[0][0].index, 2);
});

test("zero is a measurement and does not break the line", () => {
  assert.equal(measuredRuns([{ x: 1 }, { x: 0 }, { x: 3 }], "x").length, 1);
});

// --- validation verdicts -----------------------------------------------------

test("one failing metric fails the tier", () => {
  // The case that matters: on one corpus day the median ratio looked fine
  // while a single airport sat below the pre-registered floor.
  assert.equal(tierVerdict([{ passed: true }, { passed: false }, { passed: null }]), false);
});

test("all passing metrics pass the tier", () => {
  assert.equal(tierVerdict([{ passed: true }, { passed: true }]), true);
});

test("a tier with no gated metrics has no verdict", () => {
  // Purely descriptive numbers must not render a green badge.
  assert.equal(tierVerdict([{ passed: null }, { passed: undefined }]), null);
});

test("an empty tier has no verdict", () => {
  assert.equal(tierVerdict([]), null);
});
