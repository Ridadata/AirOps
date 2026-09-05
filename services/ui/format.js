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
    visibility: fmtValue(weather.visibility_m, { suffix: " m", title: "visibility not reported" }),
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
