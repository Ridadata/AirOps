// Filter within a single airport-day. UTC strings come from the read API.
export function filterArrivals(rows, term, runway, intervalStart) {
  const query = term.trim().toUpperCase();
  const start = intervalStart ? Date.parse(intervalStart.slice(0, 19) + "Z") : null;
  return rows.filter((row) => {
    if (query && ![row.callsign, row.icao24].some((v) => v?.toUpperCase().includes(query))) return false;
    if (runway && (row.runway_ident ?? "unknown") !== runway) return false;
    if (start === null) return true;
    const time = Date.parse(row.touchdown_time.slice(0, 19) + "Z");
    return time >= start && time < start + 15 * 60 * 1000;
  });
}
