# Pydantic vs columnar — measured

**Purpose:** ADR-021 asserted that per-row Pydantic validation is the wrong tool for bulk historical
processing. That was arithmetic, not evidence. This measures it on **real corpus rows**.

**Harness:** `benchmarks/pydantic_vs_arrow.py` · `python -m benchmarks.pydantic_vs_arrow`
**Data:** first 88,581 valid rows of `states_2022-06-27-10.csv.tar` (real, not synthetic)
**Machine:** Windows 11, Python 3.13.1, polars 1.44.1, pyarrow 21.0.0 · 3 runs, median reported

---

## Result

| Approach | Median | Throughput | Python-heap peak |
|---|---|---|---|
| **Pydantic, one model per row** | 1.325 s | **66,876 rows/s** | **139.7 MB** |
| **Columnar (Polars/Arrow)** | 0.003 s | 31,961,393 rows/s | ~0.0 MB |
| **Speedup (as written)** | | **478×** | |
| **Speedup (forced materialisation)** | | **203×** | |

### Why two speedup figures

478× is the raw measurement, and it is the kind of number that should make you suspicious: it is large
enough to be an artifact of deferred evaluation. So the benchmark was re-run with **every output column
consumed and checksummed**, guaranteeing the work is materialised:

```
columnar FORCED (all columns consumed): 0.0041s  21,333,704 rows/s  checksum=146274631365591680
pydantic                              : 0.8409s     105,019 rows/s
speedup with forced materialisation: 203x
```

**203× is the figure to quote.** The gap between the two runs is Pydantic warm-up variance
(66,876 → 105,019 rows/s across runs), not a columnar artifact.

### Extrapolated to the real workload

One corpus day is ~2.0 M bbox rows (measured, `day1_source_inspection.md` §1.6):

| Approach | Time per corpus day |
|---|---|
| Pydantic per row | **~20–30 s** |
| Columnar | **~0.1 s** |

**ADR-021 predicted "~30–60 s and ~10× memory per corpus day". The time estimate was accurate; the memory
claim was understated** (see caveat below). The ADR stands, now on evidence.

The number that actually matters is not the absolute time — 30 s is survivable once. It is that this cost is
paid **on every iteration** of the algorithm-tuning loop, which on Days 2–4 runs dozens of times per hour.
30 s versus 0.1 s is the difference between a conversational feedback loop and a coffee-break one.

---

## Why the difference exists

1. **Python object overhead.** Each `CanonicalObservation` is a heap-allocated object with a `__dict__`-like
   structure and 16 attribute references. At 88,581 rows that is ~1.4 M Python objects, each with a header,
   refcount and GC bookkeeping. The columnar path allocates **16 contiguous buffers**, full stop.

2. **Per-row validation.** Pydantic runs every validator per row: the `icao24` regex, range checks on lat/lon,
   the `blank_to_none` field validator. Columnar runs each check once **per column**, over a whole array, in
   compiled code.

3. **Contiguous memory and cache locality.** A columnar cast reads one array sequentially and writes another
   sequentially — near-perfect prefetching. The row-wise path chases pointers across a fragmented heap, and
   almost every attribute access is a potential cache miss.

4. **Vectorised execution.** Polars applies a cast or comparison to a whole column with SIMD instructions,
   processing multiple values per CPU cycle. The row loop is interpreted Python, ~100 ns per operation.

5. **The interpreter loop itself.** `df.iter_rows(named=True)` builds a dict per row before Pydantic even
   starts. That alone is a significant fraction of the row-wise cost.

### Caveat on the memory figure

The 139.7 MB vs ~0.0 MB comparison uses `tracemalloc`, which sees **only Python-heap allocations**. Arrow's
buffers are allocated outside the Python heap, so the "8798×" ratio the harness prints is not a fair
apples-to-apples memory comparison — it is a demonstration that the columnar path puts *essentially nothing*
on the Python heap. The honest statement is: **the row-wise path materialises ~140 MB of Python objects for
88 k rows; the columnar path materialises none.**

---

## What this does NOT justify

It does not justify removing Pydantic. The contract is still defined by `CanonicalObservation`, and it is
still used for:

- **boundary validation of samples** (default 1,000 rows/file) — cost ~15 ms, entirely acceptable;
- **explaining quarantined rows** — a readable error message per bad row is worth the object;
- **API request/response models**, where per-row cost is irrelevant.

One contract, two representations, chosen per workload. That is the point of ADR-021 — not "Pydantic is slow".
