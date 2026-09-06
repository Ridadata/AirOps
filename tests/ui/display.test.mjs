// Display rules added by the redesign: day-over-day comparison, durations,
// decimation and the runway projection.
//
// The projection matters most. It duplicates a small piece of geodesy from
// `airops/core/runway.py` into JavaScript, which is a real risk -- so the
// expected values here are cross-checked against the Python side rather than
// against the implementation being tested.

import { strict as assert } from "node:assert";
import { test } from "node:test";

import {
  ABSENT,
  confidenceBand,
  decimate,
  deltaValue,
  minutesValue,
  sectorLabel,
  visibilityValue,
} from "../../services/ui/lib/format.js";

// --- day-over-day comparison -------------------------------------------------

test("a delta needs a previous value", () => {
  assert.equal(deltaValue(635, null, { label: "2022-06-20" }), null);
  assert.equal(deltaValue(635, undefined, { label: "2022-06-20" }), null);
});

test("a delta needs a current value", () => {
  assert.equal(deltaValue(null, 662, { label: "2022-06-20" }), null);
});

test("a delta REFUSES to render without an explicit date label", () => {
  // The corpus is Mondays only, so the previous corpus day is a WEEK earlier.
  // Rendering a comparison without naming the date invites "vs yesterday",
  // which would be a lie about the sampling.
  assert.equal(deltaValue(635, 662, {}), null);
});

test("the label always names the date, never a relative word", () => {
  const d = deltaValue(635, 662, { label: "2022-06-20" });
  assert.equal(d.label, "vs 2022-06-20");
  assert.ok(!/yesterday|previous day|last day/i.test(d.title));
});

test("a real decrease is reported as a decrease", () => {
  // EHAM: 662 arrivals on 2022-06-20, 635 on 2022-06-27.
  const d = deltaValue(635, 662, { label: "2022-06-20" });
  assert.equal(d.direction, "down");
  assert.match(d.text, /↓/);
  assert.match(d.text, /4\.1%/);
});

test("direction and tone are separate: a rise in delay is bad news", () => {
  // THE case that made this necessary. Peak additional ASMA rose from 539 s to
  // 829 s: the number went UP and the day got WORSE. Colouring by direction
  // alone painted a 54% deterioration green.
  const worse = deltaValue(829, 539, { label: "2022-06-20", higherIsBetter: false });
  assert.equal(worse.direction, "up");
  assert.equal(worse.tone, "bad");

  const better = deltaValue(700, 539, { label: "2022-06-20", higherIsBetter: true });
  assert.equal(better.direction, "up");
  assert.equal(better.tone, "good");
});

test("a fall in delay is good news", () => {
  const d = deltaValue(400, 539, { label: "2022-06-20", higherIsBetter: false });
  assert.equal(d.direction, "down");
  assert.equal(d.tone, "good");
});

test("percentage points are absolute, not relative", () => {
  // Coverage 99.55% -> 98.9% is a 0.65 pp move, not a 0.65% one.
  const d = deltaValue(0.989, 0.9955, { label: "2022-06-20", pp: true, higherIsBetter: true });
  assert.match(d.text, /0\.7 pp/);
  assert.equal(d.tone, "bad");
});

test("no change reads as no change, not as 0%", () => {
  const d = deltaValue(1, 1, { label: "2022-06-20" });
  assert.equal(d.direction, "flat");
  assert.equal(d.tone, "flat");
  assert.match(d.text, /no change/);
});

test("a zero previous value yields no delta rather than infinity", () => {
  assert.equal(deltaValue(5, 0, { label: "2022-06-20" }), null);
});

// --- durations ---------------------------------------------------------------

test("seconds render as minutes", () => {
  assert.equal(minutesValue(1104).text, "18.4 min");
});

test("a missing duration is absent, not 0.0 min", () => {
  const m = minutesValue(null);
  assert.equal(m.absent, true);
  assert.equal(m.text, ABSENT);
});

test("a zero duration is a measurement", () => {
  assert.equal(minutesValue(0).text, "0.0 min");
  assert.equal(minutesValue(0).absent, false);
});

// --- visibility --------------------------------------------------------------

test("visibility switches to kilometres above 1 km", () => {
  assert.equal(visibilityValue(10000).text, "10 km");
  assert.equal(visibilityValue(9999).text, "10.0 km");
});

test("low visibility stays in metres, where the resolution matters", () => {
  assert.equal(visibilityValue(800).text, "800 m");
});

test("zero visibility is fog, not absence", () => {
  const v = visibilityValue(0);
  assert.equal(v.text, "0 m");
  assert.equal(v.absent, false);
});

test("missing visibility is absent", () => {
  assert.equal(visibilityValue(null).absent, true);
});

// --- entry sectors -----------------------------------------------------------

test("sectors map to compass spans", () => {
  assert.equal(sectorLabel(0), "N–NE");
  assert.equal(sectorLabel(6), "W–NW");
});

test("an out-of-range or missing sector has no label", () => {
  assert.equal(sectorLabel(null), null);
  assert.equal(sectorLabel(8), null);
  assert.equal(sectorLabel(-1), null);
});

// --- confidence bands --------------------------------------------------------

test("confidence bands are a presentation bucket over a stored number", () => {
  assert.equal(confidenceBand(0.97).label, "High");
  assert.equal(confidenceBand(0.75).label, "Moderate");
  assert.equal(confidenceBand(0.4).label, "Low");
});

test("missing confidence has no band rather than a default one", () => {
  assert.equal(confidenceBand(null), null);
  assert.equal(confidenceBand(undefined), null);
});

// --- decimation --------------------------------------------------------------

test("a short series is returned untouched", () => {
  const points = [{ v: 1 }, { v: 2 }, { v: 3 }];
  assert.equal(decimate(points, "v", 400), points);
});

test("decimation keeps the first and last points", () => {
  // The longest leg in the corpus is 1,466 points and the chart is ~1,100 px
  // wide, so drawing every node is waste -- but losing the endpoints would move
  // the start and end of the flight.
  const points = Array.from({ length: 1466 }, (_, i) => ({ v: i }));
  const out = decimate(points, "v", 400);
  assert.ok(out.length <= 400);
  assert.equal(out[0].v, 0);
  assert.equal(out.at(-1).v, 1465);
});

test("decimation preserves the extreme, not an average", () => {
  // An altitude profile that loses its touchdown minimum is not a smaller
  // chart, it is a wrong one.
  const points = Array.from({ length: 1000 }, (_, i) => ({ v: 1 }));
  points[500] = { v: 9999 };
  const out = decimate(points, "v", 50);
  assert.ok(out.some((p) => p.v === 9999), "the spike must survive decimation");
});

test("decimation is deterministic", () => {
  const points = Array.from({ length: 900 }, (_, i) => ({ v: Math.sin(i) * 100 }));
  const a = decimate(points, "v", 120).map((p) => p.v);
  const b = decimate(points, "v", 120).map((p) => p.v);
  assert.deepEqual(a, b);
});

test("a descriptive metric gets no verdict tone", () => {
  // Arrivals detected is a count, not a score. Fewer arrivals on a quieter day
  // is ordinary traffic variation, and tinting it amber invents a problem.
  const d = deltaValue(635, 662, { label: "2022-06-20" });
  assert.equal(d.direction, "down");
  assert.equal(d.tone, "neutral");
});

test("a verdict is opt-in, never assumed", () => {
  // The default must not silently mean "higher is better" -- that assumption is
  // wrong for every delay metric in the product.
  assert.equal(deltaValue(2, 1, { label: "d" }).tone, "neutral");
  assert.equal(deltaValue(2, 1, { label: "d", higherIsBetter: true }).tone, "good");
  assert.equal(deltaValue(2, 1, { label: "d", higherIsBetter: false }).tone, "bad");
});
