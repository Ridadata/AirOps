# Two-day rebuild verification

This run used the original local archive in an empty ClickHouse 24.8 container on a separate HTTP port. The existing warehouse was left intact. No live collector or remote storage was required.

| Stage | Recorded outcome |
|---|---|
| Input | 48 hourly archives, two Mondays in June 2022 |
| Observations | 1,211,528 and 1,214,119 after filtering and deduplication |
| Flight legs | 9,364 and 9,432 |
| dbt build | 21 successful steps, zero warnings, errors or skips |
| Derived tables | 603 airport intervals, 384 weather reports, 2,555 arrival rows |
| Tier A | 1,071 and 1,232 matched touchdowns, both gates passed |
| Tier B1 | EDDK on June 20 fell below the 0.85 floor with 172/204 or 0.8431. June 27 passed. |
| Determinism and reprocessing | 9 tests passed against the rebuilt warehouse |

The browser walkthrough used the matching existing warehouse. Schiphol on June 27 returned 635 arrivals. The MJF6B example on 18C had 1,230.578 s transit and 556.742 s additional time, displayed as 20.5 and 9.3 minutes. Desktop and mobile screenshots were captured at 1440 and 390 CSS pixels. The API is capped at 2,000 arrivals per request. Larger responses display a truncation warning.

[Rebuild procedure](../runbooks/local-replay.md) · [Reference tables](corpus_and_results.md)
