import { strict as assert } from "node:assert";
import { test } from "node:test";
import { filterArrivals } from "../../services/ui/lib/arrivals.js";

const at = (time, runway_ident, callsign) => ({
  touchdown_time: "2022-06-27T" + time, runway_ident, callsign, icao24: "abc123",
});
const rows = [at("09:15:00", "18C", "MJF6B"), at("09:29:59.9", null, null), at("09:30:00", "18R", "TRA19V")];

test("an interval includes the first instant and excludes the next quarter-hour", () => {
  assert.deepEqual(filterArrivals(rows, "", "", "2022-06-27T09:15:00"), rows.slice(0, 2));
});
test("callsign search combines with runway and ignores case and whitespace", () => {
  assert.deepEqual(filterArrivals(rows, " mjf ", "18C"), [rows[0]]);
  assert.deepEqual(filterArrivals(rows, "mjf", "18R"), []);
});
test("aircraft search and abstentions work without a callsign", () => {
  assert.deepEqual(filterArrivals(rows, "ABC", "unknown"), [rows[1]]);
});
test("clearing filters restores late arrivals beyond the original limit", () => {
  assert.equal(filterArrivals(Array(635).fill(rows[0]), "", "").length, 635);
});
