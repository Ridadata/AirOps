# ADR-034 — A framed, fsynced spool between the collector and object storage

**Status:** accepted · **Date:** 2026-09-21 · **Implements:** §22, FR-02, FR-03 · **Fixes:** a data-loss bug in the previous collector

## Context

An audit of the live path found FR-03 wholly unimplemented — no uploader, no
checkpoint, no object-storage client anywhere — which meant **local disk loss
cost 100% of everything ever collected**. It also found a bug in the collector
itself.

`append_response` opened the segment in append mode and never inspected it. A
killed collector left a torn final line with no trailing newline, so the first
write after restart was glued onto that fragment:

```
{"time": 165628801{"time":1656288010,"states":[...]}
```

Two responses destroyed, not the "at most the response in flight" the docstring
promised. Worse, once later polls appended below it, the unreadable line sat in
the **middle** of the segment, where both the adapter and the test helper
skipped it silently.

The crash test did not catch this because **it never restarted the collector**.
It killed once and read the corpse. Newline-delimited JSON is detectable-on-tear
only while the damage stays at the end of the file, and a restart is exactly
what moves it.

Two further defects: `polls_succeeded` was incremented *before* the write, so a
poll that stored nothing still counted toward completeness; and an `OSError`
from a full disk matched no `except` clause and ended the run, which is the
opposite of §22.2's backpressure rule.

## Decision

**Implement §22.2 as written: framed records, fsynced appends, explicit sealing,
an uploader, and a checkpoint.**

```
len u32 │ crc32 u32 │ payload
```

The framing was chosen over keeping NDJSON deliberately. With a length and a
CRC, every record carries its own proof, so recovery becomes *"truncate to the
end of the last frame that verifies"* rather than *"truncate to the last newline
and hope"* — and corruption anywhere in the file is found rather than stepped
over. That is the precise capability whose absence caused the bug.

**The codec lives in `airops/contracts/`**, with the segment naming and sealing
conventions. It is a contract: the collector writes it and the pipeline's live
adapter reads it. §58's "NO shared deps" for the collector means sharing the
vocabulary, not the code either side of it — the same argument that puts
`arrow_schema.py` there. Four import-linter contracts now enforce it.

**Sealing reuses the repository's own idiom.** A `<segment>.ok` sidecar holding
the byte count, exactly as `scripts/fetch_hour.sh` and
`OpenSkySampleAdapter.local_files()` already do. `is_sealed` requires the marker
*and* a matching size: a marker alone could have been written before the last
flush landed, and a size alone proves nothing about whether anyone finished.

**The upload order is the whole design.** PUT → read back and verify → append to
the checkpoint → fsync → eligible for deletion after a grace. A checkpoint
written *first* would claim an upload that may never have happened and authorise
deleting the local copy. Written afterwards, the worst case is an upload nobody
recorded, repaired by doing it again — which is safe because the object key is
derived from the segment's own filename, so a re-upload overwrites
byte-identically.

## Rejected

**zstd compression**, which §22.2 names. It adds a dependency and a failure mode
between the data and the disk, and buys only storage cost that this project does
not yet pay. Revisit when storage is actually billed.

**A queue, a broker, or an orchestrator.** A file, an fsync and a rename are the
entire mechanism. Anything else would be infrastructure standing in for a
guarantee the filesystem already makes.

**OAuth2 and adaptive scheduling** (FR-01). Real gaps, and separate ones.

## Consequences

- The on-disk format changed, so the live adapter, its fixtures and the
  equivalence-test fixture were all updated. The equivalence property itself is
  unchanged and still passes: archive and live still produce identical canonical
  output, now with the live side framed.
- `services/collector/` exists as its own package, per §58.
- `boto3` becomes a runtime dependency of the collector — dev-only elsewhere,
  and forbidden from `airops.core` by contract.
- The loss bounds in §22.3 become claimable for the first time. What is claimed
  and what is not is set out in docs/measurements/live_durability.md.

## Limitations, stated rather than implied

- **fsync is a promise the disk makes.** It bounds loss against process and OS
  crashes. A drive that lies about its write cache is outside what this proves.
- **Upload is to an emulator.** The path is exercised; off-site durability still
  needs a real provider. G6 stays blocked (ADR-032, ADR-033).
- **One writer per spool directory.** Sequence allocation scans the directory;
  two concurrent collectors would need leasing, which nothing needs yet.
- **A torn record is lost, not recovered.** Truncation is the correct answer for
  a record that was never fsynced, but it is still a loss of that one record —
  which is what the bound says.
