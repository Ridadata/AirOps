// The read API, as functions.
//
// Every call goes through `request()`, so an HTTP failure surfaces as an Error
// with the server's own detail message rather than as a screen that silently
// renders nothing.

const BASE = "/v1";

async function request(path) {
  const response = await fetch(`${BASE}${path}`, { headers: { Accept: "application/json" } });
  if (!response.ok) {
    let detail = `${response.status} ${response.statusText}`;
    try {
      const body = await response.json();
      if (body && body.detail) detail = String(body.detail);
    } catch {
      // Non-JSON error body: the status line is the best we have.
    }
    throw new Error(detail);
  }
  return response.json();
}

const q = (params) =>
  Object.entries(params)
    .filter(([, v]) => v !== null && v !== undefined && v !== "")
    .map(([k, v]) => `${encodeURIComponent(k)}=${encodeURIComponent(v)}`)
    .join("&");

export const health = () => request("/health");

export const airports = () => request("/airports");

export const intervals = (icao, day) =>
  request(`/airports/${encodeURIComponent(icao)}/intervals?${q({ day })}`);

export const airportState = (icao, day) =>
  request(`/airports/${encodeURIComponent(icao)}/state?${q({ day })}`);

export const arrivals = (icao, day, limit = 500) =>
  request(`/airports/${encodeURIComponent(icao)}/arrivals?${q({ day, limit })}`);

export const runways = (icao) => request(`/airports/${encodeURIComponent(icao)}/runways`);

export const flight = (legId) => request(`/flights/${encodeURIComponent(legId)}`);

export const trajectory = (legId) =>
  request(`/flights/${encodeURIComponent(legId)}/trajectory`);

export const validation = (day) => request(`/validation/summary?${q({ day })}`);

export const search = (term) => request(`/search?${q({ q: term })}`);

/**
 * Fetch several things, tolerating individual failures.
 *
 * A screen that needs four panels should render the three that loaded rather
 * than showing one error for all of them. Callers get `{ok, value}` per entry
 * and decide what a partial page looks like.
 */
export async function settle(entries) {
  const keys = Object.keys(entries);
  const results = await Promise.allSettled(keys.map((k) => entries[k]));
  return Object.fromEntries(
    results.map((r, i) => [
      keys[i],
      r.status === "fulfilled"
        ? { ok: true, value: r.value, error: null }
        : { ok: false, value: null, error: r.reason?.message || "request failed" },
    ])
  );
}
