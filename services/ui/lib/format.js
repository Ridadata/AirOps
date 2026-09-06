// Pure formatting rules for the operator UI. No DOM, no fetch -- so they can be
// tested directly, which is the only reason the rule below is verifiable at all.
//
// THE RULE: absent is not zero.
//
// The API returns null for every measurement that was not taken: no transit
// could be computed, no METAR matched, no ceiling was reported. Rendering any
// of those as 0 turns a gap in the data into a confident operational claim --
// "no delay", "no cloud", "no visibility" -- and each of those is a different
// and much stronger statement than "we did not measure this".
//
// Every value on a screen goes through these functions, and none of them
// contains `|| 0` or `?? 0`. A test asserts that the UI source does not either.

export const ABSENT = "—"; // em dash

/**
 * Format a number for display, or report it as absent.
 * @returns {{text: string, absent: boolean, title: string|null}}
 */
export function fmtValue(value, { digits = 0, suffix = "", title = "not measured" } = {}) {
  if (value === null || value === undefined || Number.isNaN(value)) {
    return { text: ABSENT, absent: true, title };
  }
  return { text: value.toFixed(digits) + suffix, absent: false, title: null };
}

/**
 * Format a ratio as a percentage.
 *
 * A null ratio means the denominator was empty -- no arrivals, so coverage is
 * undefined rather than perfect. Showing 100% there would claim complete
 * coverage of nothing.
 */
export function pctValue(value, digits = 1) {
  if (value === null || value === undefined || Number.isNaN(value)) {
    return {
      text: ABSENT,
      absent: true,
      title: "no denominator: nothing was observed",
    };
  }
  return { text: (value * 100).toFixed(digits) + "%", absent: false, title: null };
}

/** UTC HH:MM from an ISO timestamp, without pulling in a date library. */
export function hhmm(iso) {
  return String(iso).slice(11, 16);
}

/**
 * Weather cells for one interval.
 *
 * When the join did not match, EVERY field is absent -- not the stored value.
 * An unmatched ASOF join in ClickHouse carries column defaults, which once
 * produced a METAR age of 1.66 billion seconds and a visibility of 0 m. A
 * visibility of 0 m is dense fog; showing it for "no report" would be a
 * fabricated operational condition.
 */
/**
 * Visibility, in the unit an operator reads it in.
 *
 * METAR reports metres, but 10,000 m is "10 km" to anyone in an ops room and
 * 800 m stays 800 m because that is the resolution that matters near minima.
 */
export function visibilityValue(metres) {
  if (metres === null || metres === undefined || Number.isNaN(metres)) {
    return { text: ABSENT, absent: true, title: "visibility not reported" };
  }
  return metres >= 1000
    ? { text: `${(metres / 1000).toFixed(metres % 1000 === 0 ? 0 : 1)} km`, absent: false, title: null }
    : { text: `${metres} m`, absent: false, title: null };
}

export function weatherCells(weather) {
  if (!weather || !weather.matched) {
    const absent = (title) => ({ text: ABSENT, absent: true, title });
    return {
      visibility: absent("no METAR at or before this interval"),
      ceiling: absent("no METAR"),
      wind: absent("no METAR"),
      age: absent("no report matched"),
    };
  }
  return {
    visibility: visibilityValue(weather.visibility_m),
    ceiling: fmtValue(weather.ceiling_ft, { suffix: " ft", title: "no ceiling reported (clear)" }),
    wind: fmtValue(weather.wind_speed_kt, { suffix: " kt", title: "wind not reported" }),
    age: fmtValue(weather.metar_age_s, { suffix: " s", title: "age unknown" }),
  };
}

/**
 * Split intervals into contiguous runs that have a measurement.
 *
 * The timeline chart must BREAK where no additional-ASMA figure exists rather
 * than joining across it: a line drawn through unmeasured quarter hours asserts
 * a trend over data that was never collected.
 */
export function measuredRuns(intervals, key = "mean_additional_asma_s") {
  const runs = [];
  let current = [];
  for (let i = 0; i < intervals.length; i += 1) {
    const value = intervals[i][key];
    if (value === null || value === undefined) {
      if (current.length) runs.push(current);
      current = [];
    } else {
      current.push({ index: i, value });
    }
  }
  if (current.length) runs.push(current);
  return runs;
}

/**
 * A tier passes only if every gated metric passes.
 *
 * Metrics without a threshold carry no verdict and must not count as passes --
 * otherwise a tier of purely descriptive numbers would render a green badge.
 */
export function tierVerdict(metrics) {
  const gated = metrics.filter((m) => m.passed !== null && m.passed !== undefined);
  if (!gated.length) return null;
  return gated.every((m) => m.passed === true);
}

// --- comparison against a previous corpus day --------------------------------

/**
 * A change between two measurements, or nothing.
 *
 * The reference design puts a "vs. previous day" badge on every card. Here that
 * comparison is REAL -- the corpus holds more than one day, so the preceding
 * corpus day is a genuine measurement rather than an invented trend.
 *
 * Two rules keep it honest:
 *   1. Returns null whenever there is no earlier day, so the badge disappears
 *      rather than showing a fabricated 0%.
 *   2. The caller must pass the actual date as `label`. The corpus is Mondays
 *      only, so the previous day is a WEEK earlier -- calling it "yesterday"
 *      would be a lie about the sampling.
 */
export function deltaValue(
  current,
  previous,
  { label, unit = "", pp = false, higherIsBetter = null } = {}
) {
  if (current === null || current === undefined) return null;
  if (previous === null || previous === undefined) return null;
  if (!label) return null;

  const diff = current - previous;
  // Percentage-point differences are absolute (a coverage move of 0.6 pp), while
  // everything else is relative. Mixing the two silently is how a chart starts
  // claiming a 600% change in a ratio.
  const magnitude = pp ? diff * 100 : previous === 0 ? null : (diff / previous) * 100;
  if (magnitude === null) return null;

  const direction = diff > 0 ? "up" : diff < 0 ? "down" : "flat";
  const arrow = { up: "↑", down: "↓", flat: "→" }[direction];
  const size = Math.abs(magnitude);
  const shown = pp ? `${size.toFixed(1)} pp` : `${size.toFixed(size < 10 ? 1 : 0)}%`;

  // The ARROW says which way it moved; the TONE says whether that is welcome.
  // They are not the same thing: a 54% rise in additional ASMA time is an
  // increase AND a deterioration, and colouring it green because the number got
  // bigger would invert the meaning of the whole card.
  //
  // `higherIsBetter: null` means the metric carries no verdict at all. Arrivals
  // detected is the case that forced this: fewer arrivals on a quieter day is
  // not a system failure, and tinting it amber would invent a problem out of
  // ordinary traffic variation.
  const better =
    direction === "flat"
      ? "flat"
      : higherIsBetter === null || higherIsBetter === undefined
        ? "neutral"
        : (direction === "up") === higherIsBetter
          ? "good"
          : "bad";

  return {
    direction,
    tone: better,
    text: direction === "flat" ? `${arrow} no change` : `${arrow} ${shown}`,
    title: `vs ${label}${unit ? ` (${unit})` : ""}`,
    label: `vs ${label}`,
  };
}

// --- durations ---------------------------------------------------------------

/** Seconds as minutes, for figures an operator thinks about in minutes. */
export function minutesValue(seconds, { digits = 1, title = "not measured" } = {}) {
  if (seconds === null || seconds === undefined || Number.isNaN(seconds)) {
    return { text: ABSENT, absent: true, title };
  }
  return { text: `${(seconds / 60).toFixed(digits)} min`, absent: false, title: null };
}

/** Seconds, kept as seconds, for figures measured at that resolution. */
export const secondsValue = (seconds, opts = {}) =>
  fmtValue(seconds, { digits: 0, suffix: " s", ...opts });

// --- entry sectors -----------------------------------------------------------

const COMPASS = ["N–NE", "NE–E", "E–SE", "SE–S", "S–SW", "SW–W", "W–NW", "NW–N"];

/**
 * A 45-degree entry octant as a compass span.
 *
 * Sector 0 spans 0-45 degrees measured FROM the airport, so an aircraft in
 * sector 0 approached from the north-east quadrant. Presentational only -- the
 * stored value is the number.
 */
export function sectorLabel(sector) {
  if (sector === null || sector === undefined) return null;
  const index = Number(sector);
  return Number.isInteger(index) && index >= 0 && index < 8 ? COMPASS[index] : null;
}

// --- confidence --------------------------------------------------------------

/**
 * A numeric confidence as a coarse band.
 *
 * This is a PRESENTATION bucket over a stored number, not a stored judgement,
 * so the numeric value is always shown alongside it. Anything else would invent
 * a categorical claim the pipeline never made.
 */
export function confidenceBand(value) {
  if (value === null || value === undefined || Number.isNaN(value)) return null;
  if (value >= 0.9) return { kind: "pass", label: "High" };
  if (value >= 0.7) return { kind: "info", label: "Moderate" };
  return { kind: "warn", label: "Low" };
}

// --- trajectory decimation ---------------------------------------------------

/**
 * Reduce a series for drawing, keeping the shape.
 *
 * The longest leg in the corpus is 1,466 points; rendering every one as an SVG
 * node is wasteful and, worse, invisible at chart width. This keeps the first
 * and last points and the extreme of each bucket, so peaks and troughs survive
 * rather than being averaged away -- an altitude profile that loses its
 * touchdown minimum is not a smaller chart, it is a wrong one.
 */
export function decimate(points, key, max = 400) {
  if (!Array.isArray(points) || points.length <= max || max < 3) return points ?? [];

  const bucketSize = (points.length - 2) / (max - 2);
  const kept = [points[0]];
  for (let b = 0; b < max - 2; b += 1) {
    const start = Math.floor(1 + b * bucketSize);
    const end = Math.min(points.length - 1, Math.floor(1 + (b + 1) * bucketSize));
    let pick = null;
    let best = -Infinity;
    for (let i = start; i < end; i += 1) {
      const value = points[i]?.[key];
      // A bucket of unmeasured points still contributes its first sample, so a
      // gap stays visible instead of being dropped out of the series.
      const score = value === null || value === undefined ? -Infinity : Math.abs(value);
      if (score > best) {
        best = score;
        pick = points[i];
      }
    }
    if (pick) kept.push(pick);
    else if (start < end) kept.push(points[start]);
  }
  kept.push(points[points.length - 1]);
  return kept;
}
