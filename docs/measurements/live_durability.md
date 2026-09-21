# Live acquisition durability — measured

ADR-034. Everything below was executed against the real OpenSky feed and the
LocalStack object store. The commands are given so it can be repeated.

```
make localstack
pytest tests/unit/test_spool_frames.py -q          # the codec
pytest tests/integration -m integration -q         # crash boundaries
pytest tests/integration -m iac -q                 # uploader + checkpoint
```

## End-to-end: collect, kill -9, restart, upload

A collector polling the live feed, killed mid-flight, restarted against the same
spool directory, then uploaded.

| Step | Result |
|---|---|
| Run 1 | 4 records spooled |
| After `kill -9` | open segment 74,556 bytes, **74,556 verified, 0 torn** |
| Run 2 (same directory) | 7 records total |
| **Records from run 1 surviving the restart** | **4 of 4** |
| **Segments carrying damage** | **none** |
| Sealed segments | 2 |
| Uploaded | 2 segments, 129,567 bytes |
| Second upload run | **0** — nothing re-uploaded |
| Stored bytes identical to local segments | yes |
| Records readable back from the object store | **7** |

Object keys are Hive-partitioned by the hour the data describes, not by upload
time:

```
raw/opensky/states/dt=2026-09-21/hour=20/seg-000000-67a71b5c.frames
raw/opensky/states/dt=2026-09-21/hour=20/seg-000001-946d91fd.frames
```

The kill in this run landed between appends rather than mid-write, so nothing
was torn. That is the common case and not a weaker test than it sounds: the
torn-write path is driven deterministically in
`tests/integration/test_spool_crash.py` by hand-crafting a half-written frame.

## The bug this replaces

The previous collector appended to the segment a dead process had left, gluing
its first record onto the fragment:

```
{"time": 165628801{"time":1656288010,"states":[...]}
```

Two responses destroyed, and the unreadable one ended up in the **middle** of
the file where every reader skipped it silently. The old crash test passed
throughout, because it killed the collector once and read the corpse — it never
started a second process against the same directory.

**Verified by mutation.** Disabling recovery *and* making a new run reopen the
abandoned segment reproduces the old behaviour, and
`test_a_writer_never_appends_onto_a_torn_fragment` fails with
`seg-000000-deadbeef.frames carries a torn record`. Restored, all crash tests
pass.

Two further defects fixed alongside, each with a regression test:

- `polls_succeeded` was incremented **before** the write, so a poll that stored
  nothing still counted toward completeness. The figure measured HTTP, not
  durability. It is now incremented only after the record is fsynced.
- An `OSError` from a full disk matched no `except` clause and ended the run.
  §22.2 says segments accumulate under backpressure; dying on the first ENOSPC
  is the opposite. It is now a counted gap.

## Loss bounds — what is now claimable

§22.3 states these as a contract. Against each, what the evidence supports:

| Failure | §22.3 claim | Supported? |
|---|---|---|
| Process crash | ≤ 1 poll interval | **Yes.** Each append is fsynced before the next begins, so at most one record can be in flight. Driven by `kill -9` in `test_a_hard_kill_loses_at_most_the_record_in_flight`. |
| Host power loss | Same | **Partly.** The fsync is present and spied on by a test. Whether the drive honours it is outside what this can prove — see below. |
| Local disk loss | ≤ 1 rotation window | **Yes, once the uploader runs.** Sealed segments are uploaded and checkpointed; unsealed data is still local-only. |
| Blob outage | 0, until disk fills | **Yes.** A failed upload leaves the segment on disk and pending, asserted in `test_a_failed_upload_leaves_the_segment_on_disk`. |
| OpenSky outage | Unrecoverable, recorded as a gap | **Partly.** Failures are counted by reason and never retried into silence. The gap is not yet persisted anywhere — it exists only in the run's output. |

## What this does NOT establish

- **fsync is a promise the disk makes.** It bounds loss against process and OS
  crashes. A drive that acknowledges a write before it is durable is outside
  what any of this proves.
- **The object store is an emulator.** LocalStack runs on the same host, in an
  ephemeral container. §42.2 already rejected this shape as durability when it
  rejected MinIO, and that argument is unchanged. **No AirOps data is off-site.**
- **G6 remains blocked.** DoD 14 needs a real provider and a cost export.
- **No live data has been ingested into ClickHouse.** The corpus and every
  validation figure in this repository remain 2022 archive data.
- **The acquisition gap is not yet a metric.** §22.3 names
  `airops_acquisition_gap_seconds_total` as first-class; failures are counted
  but no gap-seconds figure is computed or stored. That is the next observable,
  and it is the reason Datadog stays deferred until there is something worth
  watching.

## Test coverage of the crash boundaries

| Boundary | Test |
|---|---|
| Torn frame at the tail | `test_recovery_truncates_a_torn_tail` |
| Corruption in the middle | `test_recovery_stops_at_damage_in_the_middle` |
| Restart onto a torn fragment | `test_a_writer_never_appends_onto_a_torn_fragment` |
| Restart with a live child process | `test_a_restart_does_not_corrupt_the_previous_segment` |
| Abandoned segment sealed by the next run | `test_a_restart_seals_what_the_previous_run_left_open` |
| fsync actually called | `test_append_fsyncs_every_record` |
| Sequence never reused | `test_sequence_numbers_never_repeat_across_restarts` |
| Crash between PUT and checkpoint | `test_a_crash_between_put_and_checkpoint_is_repaired_by_re_upload` |
| Torn checkpoint line | `test_a_torn_checkpoint_line_costs_one_re_upload_and_nothing_else` |
| Deletion before confirmation | `test_nothing_is_deleted_before_the_checkpoint_confirms_it` |
| A PUT that stored nothing | `test_a_put_that_stores_nothing_is_not_checkpointed` |
| Unsealed segment offered for upload | `test_an_open_segment_is_refused` |
