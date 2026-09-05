# ADR-029 — The operator UI ships without a frontend framework

**Status:** accepted · **Date:** 2026-09-05 · **Supersedes:** the React choice in `project_description.md` §41

## Context

The specification called for "React + a charting library, served statically", and in the same paragraph
said the UI "is evidence that the data product works, not a design exercise". Three screens are needed:
an airport timeline, a flight detail view, and a validation report.

## Decision

**Three screens of plain HTML, CSS and ES modules. No framework, no bundler, no npm, no CDN, no charting
library.** Charts are hand-written inline SVG. The files are served as static assets by the same FastAPI
process that serves the API.

## Why

**The workload does not justify a framework.** These screens fetch JSON and render tables and two small
charts. There is no shared mutable state, no optimistic updates, no form handling, no routing beyond three
tabs. React's value is managing complexity that does not exist here, and its cost is a toolchain: a
`package.json`, a lockfile, `node_modules`, a build step in CI, and a second dependency ecosystem to keep
patched — for roughly 400 lines of display code.

**A CDN would have been worse than either option.** It keeps the repository small but makes the UI fail
whenever the network does, and this machine already demonstrates why that matters: TLS interception here
broke Python's package installs *and* dbt's package hub. A portfolio project that renders a blank page on a
restricted network is not a working demonstration.

**Vendoring the framework was the third option, and also rejected.** Committing minified third-party
JavaScript trades a network dependency for an unauditable blob in a repository whose whole argument is that
its numbers can be traced.

**The honesty rules are easier to enforce by hand.** Every number on these screens must distinguish absent
from zero, and must carry its coverage. That is a rendering discipline, not a state-management problem —
one `fmt()` helper that returns an em dash for `null` does more for correctness here than any framework.

## Consequences

- The UI works offline, from a clone, with nothing installed beyond the API's own dependencies.
- CI gains no frontend build step and no JavaScript dependency surface.
- Adding a fourth screen with genuinely interactive state would be a reason to revisit this. Three read-only
  views are not.
- Charts are limited to what is reasonable to draw by hand. Both current charts are bar and line plots over
  at most 96 points, which is comfortably within that.
- This is a **deviation from the specification**, recorded here rather than left as a silent difference
  between the plan and the build.
