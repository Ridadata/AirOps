# ADR-025 — Bounding box shifted to lon 3.25-8.25

**Status:** accepted (Day 1) · **Supersedes:** spec 7.2 (lon 3.0-8.0)

## Context

The specification 7.2 fixed the bbox at lat 49.5-54.5, lon 3.0-8.0 and tabulated each anchor airport's
40 NM ASMA ring as fitting inside it, including "EDDK: lon 6.08-8.20 (fits)".

Verified in code on Day 1 while writing `config/airports.toml`:

    EDDK 50.8659 N, 7.14274 E
    40 NM in longitude = 40 / (60 * cos(50.866 deg)) = 1.056 deg
    ring spans lon 7.143 +/- 1.056 = 6.087 .. 8.199

**8.199 > 8.0.** The spec's own table contradicts its own bbox: EDDK's ring was clipped by 0.199 deg
(~7.5 NM) on its eastern edge. A clipped ring makes ASMA entry undetectable for arrivals from that sector,
which would have produced a silent, direction-dependent bias in EDDK's ASMA transit times -- the kind of
defect that is very hard to find later because the metric still computes, it is just wrong for one sector.

## Decision

Shift the box 0.25 deg east: **lat 49.5-54.5, lon 3.25-8.25**.

Area is unchanged at exactly **5.0 x 5.0 = 25 sq deg**, so it still costs **1 OpenSky credit** per request
(the constraint that drove the box size in the first place).

## Consequences

All four rings now verified to fit, with margins asserted in code rather than in prose:

| airport | ring lon | west margin | east margin |
|---|---|---|---|
| EHAM | 3.673-5.854 | +0.423 | +2.396 |
| EBBR | 3.427-5.542 | +0.177 | +2.708 |
| EDDL | 5.701-7.833 | +2.451 | +0.417 |
| EDDK | 6.086-8.199 | +2.836 | **+0.051** |

EDDK's 0.051 deg (~2 NM) eastern margin is tight but real. If a future change moves the box or adds an
airport, the ring-fit check must be re-run -- it is a two-line calculation and it is now in the config
verification path.
