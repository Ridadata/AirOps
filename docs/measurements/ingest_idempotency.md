# Reprocessing the same partition changes nothing

Definition of Done 13. `airops ingest --day D` is advertised as safe to repeat —
after a crash, after a fix, after a fetch that turned out to be incomplete — and
that claim is worth exactly as much as a test that repeats it.

Run with `make test-integration` (needs ClickHouse up).

## How idempotency is implemented

Whole partitions are **replaced**, never upserted:

```python
ch.drop_day_partition(client, "obs_state_vector", day)
ch.drop_day_partition(client, "quarantine_observation", day)
inserted = ch.insert_arrow(client, "obs_state_vector", ...)
```

Both tables, deliberately. An early version dropped only `obs_state_vector`, so
a second run doubled the quarantine table while the observation count stayed
correct — partial idempotency, which is worse than none, because the number a
reviewer checks is the one that still looks right.

## How it is tested

Against **real ClickHouse**, because the property is not a property of the
Python code. It lives in the interaction between the partition key, the drop and
the insert; a mock would assert that the code calls the functions the code calls.

The fixture is deliberately not a clean file. Six CSV rows exercise every branch
ingest has:

| Row | Path exercised | Stored |
|---|---|---|
| valid observation | normal | ✓ |
| valid observation | normal | ✓ |
| duplicate `(icao24, event_time)` | dedup | — |
| `event_time` on the previous day | out-of-partition exclusion | — |
| position outside the bbox | bbox filter | — |
| no `lastposupdate` | quarantine | ✓ (quarantine table) |

Two observations and one quarantined row, on the first run and on the second.

**`ingested_at` is excluded from the comparison** and nothing else is. It is
wall-clock at parse time and differs on a re-run by definition — that is what
the column is for. Every other column, and every row, must match.

## Safety

The migrations qualify every table as `airops.`, so there is no separate test
database to hide in. The test therefore writes to **2022-06-13**, a Monday the
corpus does not contain, and asserts that day is empty before touching anything.
If someone later ingests it for real, the test fails loudly rather than dropping
their partition. Teardown drops the test day *and the day before it*, so a
failure of the out-of-partition guard cannot leave residue that makes the next
run fail on its own mess.

Corpus row counts were identical before and after the suite: 1,211,528 for
2022-06-20 and 1,214,119 for 2022-06-27.

## Verified by mutation

Each of these was introduced deliberately; each was caught.

| Mutation | Tests failed |
|---|---|
| Drop only `obs_state_vector` — **the historical bug** | 2, including the dedicated regression test |
| Drop neither partition | 3 |
| Keep out-of-partition rows | 1 (`test_the_previous_day_is_never_touched`) |

## One property that is deliberately *not* idempotent

The **run ledger**. Two runs happened, and the ledger records two — a log that
collapsed them would lose the fact that the partition was rewritten, which is
exactly what someone investigating a surprising number needs to see. The data is
idempotent; the audit trail of what touched it is append-only.

`RunLedger` writes a `running` row on entry and a terminal row on exit, so one
run is two rows. The test counts rows with `status = 'ok'`.

## A bug this test found in itself

The first version passed while proving nothing. `datetime(2022, 6, 13).timestamp()`
reads **local** time, so on a CEST machine every fixture row landed two hours
into the previous UTC day, ingest excluded them all as out-of-partition, and the
headline test compared two empty frames. It now asserts non-emptiness before
comparing — the same anti-vacuity discipline the UI guards use.
