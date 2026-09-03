# Day 1 — Source Inspection (measured, not assumed)

**Date:** 2026-09-01 · **Method:** real files downloaded and inspected *before* any parser was written.
Every number below is measured. Nothing here is copied from the planning documents.

---

## 1. OpenSky historical state-vector archive

### 1.1 Access

| Property | Measured value |
|---|---|
| URL pattern | `https://s3.opensky-network.org/data-samples/states/{YYYY-MM-DD}/{HH}/states_{YYYY-MM-DD}-{HH}.csv.tar` |
| Auth | **None.** Plain HTTPS GET → 200, no credentials |
| Probe | `HEAD .../2022-06-27/12/...` → `Content-Length: 179763200`, `Content-Type: application/x-tar`, `Accept-Ranges: bytes` |
| `Last-Modified` | 2024-11-01 — files are static, so caching is safe indefinitely |

### 1.2 Throughput — the day's biggest surprise

| Measurement | Result |
|---|---|
| Single connection to OpenSky S3 | **87 KB/s** (`speed_download=88690`) |
| Link baseline (Cloudflare, same moment) | **543 KB/s** (`speed_download=555728`) |
| 4 parallel connections, different files | **300 KB/s** aggregate (3.4x) |
| 6 whole-file downloads in parallel | **~106 KB/s** aggregate — *worse*, and no file completed |
| **6 parallel byte-ranges of ONE file** | **375 KB/s** |

**Conclusion:** OpenSky throttles **per connection**; the client link caps aggregate around 540 KB/s. The
winning strategy is *sequential across hours, parallel within a file*:

- one hourly file (171 MB) ~ **8-10 min**
- one full day (24 files, ~3.5-4 GB) ~ **3 h**

Implemented as `scripts/fetch_hour.sh` (range parts + resume) and `scripts/fetch_day.sh` (sequential hours,
multi-pass retry). Downloading whole files in parallel — the obvious first approach, and what the plan
implied — is actively counterproductive here.

### 1.3 Archive structure

`tar tvf` on the **complete** file:

```
-rw-r--r-- root/root   179733529  2022-06-28 03:06  states_2022-06-27-12.csv.gz
-rw-r--r-- root/root       14973  2017-08-24 15:41  LICENSE.txt
-rw-r--r-- 1001/www-data   7074  2017-09-05 10:32  README.txt
```

**Three members, not one.** Inspecting a *partial* download showed only the `.csv.gz` — which would have
produced a parser that breaks on the real thing. The tar adds essentially no compression
(179,733,529 -> 179,763,200 B).

> **Implementation consequence:** extract the `.csv.gz` member **by name** with `tarfile`. Do *not*
> `tail -c +513 | gunzip` — that works by accident on the first member and emits
> `trailing garbage ignored` when it reaches `LICENSE.txt`.

### 1.4 CSV format

Header — 16 columns, comma-delimited, no quoting observed:

```
time,icao24,lat,lon,velocity,heading,vertrate,callsign,onground,alert,spi,squawk,baroaltitude,geoaltitude,lastposupdate,lastcontact
```

Sample row:

```
1656331200,484559,52.528106689453125,7.7764892578125,226.86980400000002,270.0,-10.07872,KLM30Q  ,False,False,False,1000,10187.94,10447.02,1656331198.674,1656331200.0
```

| Aspect | Measured reality | Consequence for the adapter |
|---|---|---|
| NULL encoding | **Empty string** (`,,`) — not `NULL`, not `\N` | `null_values=[""]` on read |
| `callsign` | **Space-padded to 8 chars** (`"KLM30Q  "`); 6.5% blank | strip; empty -> NULL |
| `onground` / `alert` / `spi` | Python-style **`"True"` / `"False"` strings** | explicit string->bool map, not a numeric cast |
| `squawk` | **4-digit octal, leading zeros significant** (`"0626"`) | **must stay a string** — parsing as int corrupts it |
| `baroaltitude` / `geoaltitude` | **metres** | already SI, no conversion |
| `velocity` | **m/s** | already SI |
| `heading` | **track angle**, degrees CW from true north | map to `true_track_deg`; OpenSky's README concedes "heading" is a misnomer |
| `vertrate` | m/s, negative = descending | already SI |
| `time` | Unix seconds, **bucketed to exact 10 s** | the *snapshot* time -> `observed_at` |
| `lastposupdate` | Unix seconds, **float** | the *position validity* time -> **`event_time`** |

### 1.5 The semantic finding that matters most

The archive's bundled `README.txt` states:

> **lastposupdate** — "This unix timestamp indicates the **age of the position**. The position of the state
> vector above was already 87.64 seconds old at the time when the state vector was created (time) and
> **should not be used any longer**."
>
> "OpenSky **continues generating state vectors for 300 seconds after the last contact**."
>
> "The relationship between the three timestamps ... is `time > lastcontact >= lastposupdate`."

**So `time` is not the observation time.** OpenSky emits a state vector every bucket for every aircraft it is
tracking, **carrying the last known position forward** for up to 300 s after signal loss. Using `time` as
event time would fabricate observations — the same position attributed to many different instants, producing
a stationary aircraft in the trajectory and corrupting every downstream event.

**Decision:** `event_time = lastposupdate`, `observed_at = time`, deduplicate on `(icao24, event_time)`.
Carry-forward repeats then collapse automatically, and `observed_at - event_time` is retained as a
first-class staleness measure. This matches the spec's existing dedup rule — the archive independently
confirms it was right, and shows *why*. Recorded as ADR-024.

### 1.6 Measured statistics — full hour 2022-06-27 12:00 UTC

| Metric | Value |
|---|---|
| Rows (global) | **2,858,582** |
| Uncompressed CSV | **491,459,627 B (469 MB)**; compression 2.73:1 |
| Decompress time | **4.3 s** |
| Missing `lastposupdate` | **220,908 (7.73%)** -> no valid event time -> **quarantine** |
| Invariant `lastcontact >= lastposupdate` | **0 violations** |
| Invariant `time > lastcontact` (strict) | **fails on 2,637,674 rows (92%)** — `time == lastcontact` is normal; read the README's `>` as `>=` |

**Within the bbox (49.5-54.5 N, 3.25-8.25 E):**

| Metric | Value |
|---|---|
| Rows | **84,007 — 2.94% of global** |
| Unique `(icao24, lastposupdate)` | **70,079** -> **duplicate rate 16.6%** |
| Rows with `baroaltitude` | **70.1%** (~30% missing — a real constraint on touchdown detection) |
| Mean staleness (`time - lastposupdate`) | **20.37 s** |
| Staleness <= 15 s | **85.1%** |
| Staleness > 300 s | 291 rows |

**Projected volumes** (hour 12 is busy, so these lean high):

| Quantity | Projection |
|---|---|
| Global rows/day | ~55-65 M |
| Bbox rows/day, pre-dedup | **~2.0 M** |
| Bbox rows/day, post-dedup | **~1.7 M** |

These are **below** the spec's section 15 estimate of 4-6 M rows/day in bbox. Assumption **A4 is now measured**.

### 1.7 Download integrity — three classes of silent corruption

Repeated `Recv failure: Connection was reset` from this host during ranged fetches produced corrupt archives
that **passed every check that preceded them**. Each was found only because the next check was added:

| # | Corruption | Passes | Caught by | Observed |
|---|---|---|---|---|
| 1 | **Truncated file** | — | size vs `Content-Length` | h08 (-40 MB), h17 (-143 MB), h18 (-108 MB) |
| 2 | **Right size, not a tar** | size check | opening with `tarfile` | h07 (116,459,520 B exactly, `not a gzip file`) |
| 3 | **Right size, valid tar, corrupt gzip payload** | size + tar structure | **full decompression** | h04 (`zlib.error: invalid block type`) |

Classes 2 and 3 arise because a ranged `curl` that hits a reset and retries with `--append` can duplicate
bytes inside one part while another falls short — the parts still sum to the correct total, but the
concatenation is byte-misaligned. A related bug in the fetch scripts made this worse: the scratch directory
was keyed by hour only, so changing the part count between runs mixed parts from two different splits.
Both `fetch_hour.sh` and `fetch_url.sh` now key it by part count.

**Why this matters more than it looks.** A truncated `.csv.gz` decompresses *cleanly up to the cut point* —
demonstrated in 1.3, where the CSV schema was read from a partial download. Ingest would therefore have
produced a short hour with **no error at all**, and every downstream count (arrivals, throughput, ASMA
transit) would have been quietly wrong.

**Verification adopted:** `scripts/verify_archive.py` — size match **plus** consuming the entire decompressed
member. ~4 s per hourly archive, paid once at fetch time. An archive is usable only when it carries a `.ok`
marker written after that check, and `OpenSkySampleAdapter.local_files()` ignores anything without one and
reports what it skipped. Regression tests pin all three classes in `tests/unit/test_verify_archive.py`.

**S3 ETag was evaluated as a cheaper alternative and rejected:** it equals the file MD5 only for single-part
uploads (h12 `101b7a7a6d1b49e21824e148a07a7f66` matches exactly), while larger objects carry a multipart
ETag (h16 `33985bfc2f442eb674e1574d7da2c09f-42`) that is not the file's MD5.

Measured decompression ratios on verified archives:

| hour | compressed | decompressed |
|---|---|---|
| 09 | 124,590,080 | 342,588,373 |
| 12 | 179,763,200 | 491,459,627 |
| 15 | 218,327,040 | 596,360,288 |
| 16 | 217,917,440 | 595,570,873 |

### 1.8 Licensing — a binding agreement ships inside every archive

`LICENSE.txt`, bundled in the tar:

> "...grants You a limited, non-exclusive, non-transferable ... license to copy, modify, and use the data ...
> **solely for the purpose of non-profit research, non-profit education, commercial internal testing and
> evaluation of the data, or for government purposes.**"

Confirms fact **F7**. The project is research / non-commercial and must say so. The archive's own
`LICENSE.txt` is retained beside the raw data as the licence of record.

---

## 2. Deviations from the specification, found by real data

| # | Spec said | Reality | Action |
|---|---|---|---|
| **D1** | bbox `lon 3.0-8.0`; section 7.2 claims "EDDK ring 6.08-8.20 fits" | **EDDK's ring reaches lon 8.199 > 8.0** — the spec's own table contradicts itself | Shifted bbox to **3.25-8.25**. Still exactly 25 sq deg (1 credit). All four rings now verified in code (ADR-025) |
| **D2** | tar contains one `.csv.gz` | **three** members (`.csv.gz`, `LICENSE.txt`, `README.txt`) | extract by member name via `tarfile` |
| **D3** | archive-to-`time_position` mapping unspecified | `lastposupdate` is position validity; `time` is a 10 s bucket carrying stale positions forward up to 300 s | `event_time = lastposupdate`; `observed_at = time` (ADR-024) |
| **D4** | download ~2.5 GB/day, trivially | **87 KB/s per connection**; naive parallel-file download is *slower*; and ranged retries silently corrupt files | parallel byte-ranges + full decompression verification (1.7) |
| **D5** | bbox ~ 5-6% of global; 4-6 M rows/day | **2.94%**; ~2.0 M rows/day | estimates replaced with measurements |
| **D6** | `heading` | is **track angle**, per OpenSky's README | mapped to `true_track_deg` |

---

## 3. Still to verify

- OPDI archive structure, schema and event coverage at the four airports -> `docs/measurements/opdi_census.md`
- OurAirports CSV layout and runway threshold availability -> done, SHA-pinned
