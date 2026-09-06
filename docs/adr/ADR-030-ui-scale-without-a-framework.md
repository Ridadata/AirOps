# ADR-030 — The no-framework decision holds at thirteen modules

**Status:** accepted · **Date:** 2026-09-06 · **Revisits:** ADR-029

## Context

ADR-029 chose plain HTML, CSS and ES modules over React, and named its own
trigger for review: *"Adding a fourth screen with genuinely interactive state
would be a reason to revisit this."* It also justified the decision for
"roughly 400 lines of display code" and limited charts to "what is reasonable to
draw by hand".

The redesign pushed on all three clauses at once. The frontend is now thirteen
modules and about 2,600 lines, with client-side routing, URL state, a search box
with keyboard activation, cross-component selection linking a chart to a table,
and four hand-drawn SVG charts — one of which projects latitude and longitude
onto a plane.

That is materially more than ADR-029 was arguing about, and this project's
convention is that a deviation gets a record rather than happening quietly.

## Decision

**The decision stands. No framework, no bundler, no npm, no CDN.**

## Why it still holds

**The growth is in surface area, not in state.** Thirteen small modules doing
one thing each is not thirteen times the complexity of one large one — it is the
same work, addressable. What React manages is *shared mutable state across a
component tree*, and there still is not any: each screen fetches, renders once,
and re-renders a region when the user picks an interval. The single piece of
cross-component state — the selected quarter hour, shared by the chart and two
tables — is one integer and one `paint()` call, and it did not want a reducer.

**Routing turned out to be a constraint, not a reason.** The UI is served by
`StaticFiles` with no SPA fallback, so a router had to use query parameters
regardless of framework. `URLSearchParams` plus `popstate` is twenty lines and
is the whole feature.

**The offline requirement has hardened, not softened.** Since ADR-029 was
written, TLS interception on the development machine broke pip installs *and*
dbt's package hub. A frontend toolchain would add a third dependency tree
fetched over the network to a project that has already been bitten twice, and a
CDN-loaded framework would fail exactly where this environment fails.

**The charts justify themselves.** They are not generic bar charts a library
would do better. Each encodes a project-specific rule: the timeline must BREAK
where no transit was measured, the altitude profile must not interpolate across
coverage gaps, and the runway diagram must be geometrically correct rather than
decorative. Every charting library would have to be fought to do the first two,
because "join the dots" is their default and here it is a lie.

## What changed as a result

- Split into `lib/`, `charts/`, `pages/` and a `shell.js` entry point, with a
  token-based CSS system across five stylesheets.
- `lib/` is leaf-only by convention: no module there may import the shell, since
  a cycle would surface as a runtime `ReferenceError` with no build step to
  catch it.
- Modules import each other with RELATIVE specifiers; only `index.html` uses
  absolute `/ui/...` paths, because the document is served under two URLs.
- A test now resolves every import specifier and asset href to a real file with
  exact case. Without it, deleting a module and forgetting its importer left the
  whole UI blank with every other assertion still green.

## When to revisit again

Genuine multi-view shared state — a filter that several screens must agree on, an
editable resource, or optimistic updates against a write API. None of those
exist while the API is read-only.

Also revisit if the chart code needs interaction beyond hover and click:
brushing, zooming and panning are where hand-rolled SVG stops being cheaper than
a library.
