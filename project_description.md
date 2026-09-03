# AirOps — Engineering Specification

**Near-real-time reconstruction of European airport arrival performance from raw ADS-B**

| | |
|---|---|
| **Version** | **2.1 — 7-day build, scope-compressed** (v1.0 assumed ~3 months; v2.0 replanned; v2.1 cut scope) |
| **Date** | 2026-09-01 |
| **Author** | Rida — Data Engineering, ENSA Al Hoceima (graduating 2027) |
| **Status** | Architecture approved; execution plan in `execution_plan_7days.md` |
| **Scope of this document** | Product requirements, software + data architecture, cloud plan, ML system design, reference material |
| **Execution plan** | **→ [`execution_plan_7days.md`](execution_plan_7days.md)** — the day-by-day build plan supersedes §61–65 |
| **Learning system** | **→ [`docs/learning/LEARNING_ROADMAP.md`](docs/learning/LEARNING_ROADMAP.md)** |
| **Licence posture** | Research / non-commercial. OpenSky data may not be used commercially without written permission |

---

## 0. Confirmed Facts vs Assumptions

This table exists so a reviewer can immediately separate what was verified from what was assumed. Nothing
below this table contradicts it. Every "confirmed" row has a source link in §10.

### 0.1 Confirmed facts

| ID | Fact | Impact |
|---|---|---|
| F1 | OpenSky removed Basic auth on 2026-03-18; OAuth2 client-credentials only, tokens expire after 30 min | Ingestion needs token lifecycle management from day one |
| F2 | Credit quotas **per endpoint per day**: anonymous 400, standard 4 000, active feeder 8 000, licensed 14 400/hour | Hard ceiling on acquisition rate |
| F3 | `/states/all` costs **1 credit for bbox ≤ 25 sq°**; 2 for 25–100; 3 for 100–400; 4 for global | Small box + frequent polling dominates large box + sparse polling |
| F4 | Authenticated users may request state vectors **only up to 1 hour in the past**; `t < now-3600` returns 400. Resolution 5 s | **State vectors cannot be backfilled.** Uncollected data is permanently lost |
| F5 | OpenSky may **block hyperscaler IP ranges** ("may block AWS and other hyperscalers due to generalized abuse from these IP addresses") | Cloud-hosted acquisition is a risk, not a default |
| F6 | Historical archive is **Trino**, access by application; university researchers eligible; partition filter on `hour`/`day` mandatory; 30-min query cap; 2 concurrent + 2 queued | Backfill is possible but not guaranteed |
| F7 | OpenSky is **non-commercial**; for-profit use requires written permission | Project must be labelled research/portfolio |
| F8 | aviationweather.gov: worldwide METAR/TAF/SIGMET; JSON/GeoJSON/CSV/XML; **100 req/min**; ~400 rows/response; **30 days** of history; gzip cache files refreshed every 1–10 min; no CORS | Weather is generous; cache files avoid rate pressure |
| F9 | EUROCONTROL publishes **daily per-airport arrival ATFM delay by cause** (2019→present), **daily airport traffic** (2016→), daily ATFM slot adherence, daily pre-departure delay — CSV/Excel, ongoing | Free authoritative ground truth at **daily** granularity |
| F10 | **ASMA additional time** = observed transit from a **40 NM radius cylinder** to landing, minus an unimpeded reference time segmented by **entry sector × aircraft class × arrival runway**; published **monthly** | A published metric definition we can reimplement and be scored against |
| F11 | **OPDI** (EUROCONTROL PRC × OpenSky): 67 M flights, 1.6 B events, 3.2 B measurements, **Jan 2022 – Jul 2026**, Parquet, bbox SW[-25.87, 26.75] NE[49.66, 70.26]. Events include lift-off (T08), 40 NM crossings (T11/T14), touchdown (T17), runway vacated (T19), on/off-block, holding start/end | Independent event-level benchmark + cold-start history |
| F12 | OurAirports CSVs (airports, runways, navaids, frequencies, countries, regions) — **public domain**, rebuilt nightly | Free reference data incl. per-threshold runway lat/lon, heading, length |
| F13 | OSM `aeroway=runway/taxiway/apron/aerodrome` provides airport surface polygons under ODbL | Surface inference without a spatial database |
| F14 | **AKS Free tier control plane = $0/hr** (no SLA); Standard = $0.10/hr ≈ $72/mo | Kubernetes learning is affordable on Azure in a way it is not on EKS |
| F15 | **Azure for Students: $100 credit, 12 months, renewable yearly, no credit card**, institutional email verification required. When credit is exhausted the subscription is **disabled, not charged** | Structurally guarantees the €0 personal-spend constraint |
| F16 | Azure free account (separate offer) includes 750 h/mo of B1s / B2pts v2 / B2ats v2 for 12 months + 5 GB Blob LRS | May or may not stack with Students — see A2 |
| F17 | Azure **default outbound access is being retired**; new VNets on API versions after 2026-03-31 require an explicit egress path (public IP, NAT Gateway, or LB outbound rule) | A public IP (~$3.65/mo) becomes a mandatory line item for any VM |
| F18 | EUROCONTROL **NM B2B** (machine-readable ATFM regulations) is restricted to organisations engaged in ATFM/airline/airport operations | **No accessible event-level ATFM ground truth.** Forces validation Tier C to be correlation-only |
| F19 | adsb.lol offers a keyless open ADS-B API under **ODbL 1.0**; rate limits dynamic, API keys planned for feeders | Viable secondary source — post-V1 |
| F20 | ClickHouse provides `greatCircleDistance`, `geoDistance`, `pointInPolygon`, `geoToH3`, polygon dictionaries; runs single-node from ~4 GB RAM | Geospatial work needs no second database |
| **F21** | **OpenSky publishes free, credential-free, downloadable raw state-vector archives** at `https://s3.opensky-network.org/data-samples/states/YYYY-MM-DD/HH/states_YYYY-MM-DD-HH.csv.tar` — **one full day per week (Mondays)**, 24 hourly files, **10-second resolution**, CSV/Avro/JSON. Columns: `time, icao24, lat, lon, velocity, heading, vertrate, callsign, onground, alert, spi, squawk, baroaltitude, geoaltitude, lastposupdate, lastcontact` | **This is the single most important fact in the replan.** It supplies real raw observations without Trino, without approval, and without waiting |
| **F22** | **Sample-archive coverage runs 2017-06 → 2022-06-27** [verified by S3 listing]. File sizes ~60–150 MB/hour, **~2.5 GB per full day** (CSV, 2021 traffic levels) | Bounds the download budget; 6 Mondays ≈ 19 GB |
| **F23** | **OPDI covers Jan 2022 onward (F11); the sample archive ends 2022-06-27 ⇒ 25 overlapping Mondays (2022-01-03 → 2022-06-27)** hold **both** raw state vectors **and** independent ground-truth events for the same flights | **Tier A validation becomes possible on Day 3 instead of Day 60.** This overlap is the project's critical resource |
| **F24** | The **Iowa Environmental Mesonet ASOS archive** (`mesonet.agron.iastate.edu/cgi-bin/request/asos.py`) serves free, keyless, worldwide historical airport observations including raw METAR text, with an IP-based rate limit | Supplies 2022 QNH and weather, which aviationweather.gov's 30-day window (F8) cannot |
| **F25** | The sample archive is **Mondays only** | Reference times and baselines are Monday-derived; Tier B against a full-month published figure is therefore a **sampling comparison, not a like-for-like one** — see §27.2 |

### 0.2 Assumptions (to be resolved, with fallbacks)

| ID | Assumption | Resolution | Fallback if wrong |
|---|---|---|---|
| ~~A1~~ | ~~OpenSky grants Trino research access~~ | **RESOLVED — dependency eliminated.** F21 supplies raw historical state vectors directly. **V1 has zero dependency on Trino** | n/a |
| A6 | OPDI event coverage at EHAM/EBBR/EDDL/EDDK on the overlap Mondays supports a meaningful Tier A sample | **Day 1, before committing to Day 3**: `airops opdi-census` measures the eligible population and **sets the sample target from it** (§27.2) | Add corpus Mondays; if still thin, widen the airport set. **The timing thresholds never move** |
| A7 | The `.csv.tar` archives contain a compressed CSV in a structure our parser can stream | **Day 1 Hour 0**: `tar tvf` one file before writing the parser | Use the Avro variant, which is self-describing |
| A8 | IEM carries EHAM/EBBR/EDDL/EDDK | Day 1 | NOAA ISD; worst case run without QNH and flag reduced confidence |
| A2 | Azure for Students entitles the 12-month free VM/storage grants of F16 | Phase 0, empirically | Irrelevant to V1 — the selected posture does not use a continuous VM |
| A3 | ansperformance.eu download terms permit research reuse with attribution | Phase 0, read terms | Cite published figures rather than redistribute files |
| A4 | Peak concurrent aircraft in the selected bbox is 400–900 | **Phase 0 measures it** | Adjust cadence and storage estimates; no downstream design change |
| A5 | OPDI's holding-event algorithm is documented enough to be a fair benchmark | Phase 0, read methodology | Demote holding to cross-check only; touchdown/lift-off/40 NM remain Tier A |

### 0.3 Numbers in this document

Every figure below is labelled **[measured]**, **[list price]**, or **[estimate — must measure]**.
No estimate may be promoted to the README without measurement. This rule is enforced by a CI check (§47).

### 0.4 How to read this document after the v2.0 replan

This document was written assuming a ~3-month build. It has been **replanned for a 7-day intensive
AI-assisted build**. Rather than delete the deeper material — which remains correct and useful — sections are
labelled:

| Label | Meaning |
|---|---|
| **[7-DAY V1]** | In scope for the seven-day build. Execution detail lives in `execution_plan_7days.md` |
| **[POST-V1]** | Correct and retained as reference, but deliberately **not** built in seven days |
| **[REVISED v2.0]** | Materially changed by the replan; the text here is current |

The **architecture, schemas, algorithms, geospatial strategy, security reasoning and cost analysis are
unchanged** — they were never the reason the old plan took three months. What changed is the **source of
historical data**, which removes calendar time from the critical path:

> **v1.0 critical path:** collect live data for 60 days → validate → ship.
> **v2.0 critical path:** download 25 historical Mondays that already have independent ground truth →
> validate on Day 3 → demonstrate live acquisition in parallel.

Sections materially revised: **§1** (summary), **§3** (business framing), **§17b** (dual-path architecture,
new), **§27.2** (validation tiers), **§33.2** (ASMA calibration), **§61–65** (roadmap → superseded),
**§71** (Definition of Done). Everything else stands as written.

---

## 1. Executive Summary **[REVISED v2.0]**

**AirOps is an open-data aviation operations intelligence and reconstruction platform. It demonstrates how
much of an airport's arrival operational state can be reconstructed independently, from public surveillance
and weather data alone — and it proves the reconstruction is sound by validating it against independently
produced aviation datasets.**

European airports and ANSPs are assessed on a small set of officially-defined operational metrics —
**arrival ATFM delay**, **ASMA additional time**, **arrival throughput**. EUROCONTROL publishes them on a
**monthly cadence with weeks of lag** (F9, F10), from data submitted by operators.

To be clear about the framing: **airports and ANSPs already operate excellent proprietary systems** — radar,
A-CDM, AMAN, stand-management platforms — and they see far more than AirOps ever will. AirOps is not filling a
capability gap in their control rooms. What it demonstrates is different and more interesting:
**how much of that operational picture is recoverable from open data by an outside observer**, and how
rigorously that reconstruction can be proven correct. That is a data-engineering result, not an operations
product.

The system reconstructs, from raw ADS-B state vectors and aviation weather: flight legs, trajectories, ASMA
40 NM entry, touchdown, runway assignment, holding, ASMA transit and additional time, arrival throughput and
weather-contextualised operational timelines — for four Northwest-European airports.

The engineering substance is not throughput. The workload is roughly **15 state vectors per second**
[estimate], which is small data, and the document rejects Kafka, Flink, Spark, Iceberg and Kubernetes on
exactly that arithmetic (§16.6). The substance is **temporal and geospatial correctness under sparse,
unreliable, partly unbackfillable observations**, and — above all — **external validation** rather than
self-assessment.

**The v2.0 unlock.** OpenSky publishes free, credential-free archives of raw state vectors at 10-second
resolution for one full day per week through June 2022 (F21, F22). OPDI publishes independently-derived
flight events from January 2022 (F11). **The 25 overlapping Mondays (F23) provide raw input and independent
ground truth for the same flights**, so event-level validation is available immediately rather than after
months of collection. A **dual-path architecture** (§17b) feeds historical archives and live collection into
one canonical observation model, so every algorithm is identical on both paths — proven by an equivalence
test, not by assertion.

**V1 is seven intensive days and excludes machine learning and Kubernetes.** Both are specified here with
their interfaces designed in advance, because a validated reconstruction pipeline is worth more than a
half-built model sitting on unvalidated features.

---

## 2. Product Vision

> AirOps turns crowdsourced aircraft position broadcasts into the airport arrival-performance metrics that
> European operations teams are actually measured on, fast enough to act on rather than only to report on.

Three-year direction, in order of decreasing confidence:

1. **Today's problem (V1).** Recompute published arrival metrics in near-real-time for four airports, and
   prove the reconstruction is correct by external comparison.
2. **Next (post-V1).** Nowcast the same metrics 30–90 minutes ahead, so the question shifts from "how bad is
   it now" to "how bad will it be when the next bank arrives".
3. **Later.** Extend from arrivals to the full turnaround (taxi-out, stand occupancy), and from single
   airports to network propagation.

What AirOps is explicitly **not**: a map of aeroplanes.

---

## 3. Business Problem **[REVISED v2.0]**

### 3.1 What AirOps is actually solving

**The honest framing first.** Airports, ANSPs and airlines run sophisticated operational systems. They have
radar, A-CDM, arrival managers, stand allocation and surface movement data that AirOps cannot see. Any claim
that they are "flying blind" would be false and a reviewer would know it immediately.

The real problem AirOps addresses is the **open-data reconstruction problem**:

> Operational performance data in aviation is *asymmetric*. Operators hold rich data privately; the public,
> researchers, and smaller stakeholders receive aggregated figures monthly, weeks late. **How much of an
> airport's arrival operational state can an outside observer reconstruct from open surveillance and weather
> data alone — and how rigorously can that reconstruction be proven correct?**

That is a genuine, unsolved, measurable engineering question. It is also exactly the kind of question a data
engineer is paid to answer: *given imperfect, sparse, third-party observations, can you rebuild the truth, and
can you prove it?*

### 3.2 Who benefits from an open reconstruction

| Consumer | Why an open reconstruction has value even though operators have better data |
|---|---|
| **Researchers / performance analysts** | Reproducible, independent measurement not dependent on operator submissions — the same motivation that produced OPDI itself |
| **Smaller stakeholders** | Regional airports, handlers and small carriers often lack access to network-wide performance tooling |
| **Cross-airport comparison** | An independent, uniformly-computed metric across airports, unaffected by differing submission practices |
| **Transparency** | The PRC created OPDI precisely because independent measurement has value. AirOps is a small, honest instance of the same idea |

### 3.3 Why this is worth engineering

The metric definitions exist and are agreed across Europe (F10). The input data is public. What is hard —
and what makes this a real project — is doing the reconstruction *correctly* from sparse, noisy, incomplete
crowdsourced observations, and then **proving** it against an independent implementation rather than asserting
it. That difficulty is the project.

### 3.4 Honest limits, stated up front

- ADS-B coverage is incomplete. Some flights are invisible; our population differs from EUROCONTROL's.
- We **infer** runway assignment and event times; authoritative sources **measure** them.
- Operators have better data. AirOps is interesting because it is *open, reproducible and validated* — never
  because it is more accurate.
- The historical corpus is **Mondays only** (F25), which constrains every baseline and every comparison.

These limits appear in the README and in the UI, not only here.

---

## 4. Why This Project Matters

For the operator: a live number where there was previously only a feeling.

For the engineer: this project is chosen specifically to attack gaps in an existing portfolio
(Veritas — entity resolution on Dagster/Iceberg; CasaMotion — Kafka/Flink/Spark streaming; AetherSignal —
temporal ML; Job Intelligent — NLP/embeddings). Those already demonstrate distributed processing and ML.
None demonstrate:

- cloud infrastructure managed as code,
- an unbackfillable data source with a durability contract,
- geospatial-temporal inference with confidence and provenance,
- **externally validated** output rather than self-assessed output,
- operational ownership (SLOs, runbooks, cost control).

AirOps is scoped to attack exactly those five, and to avoid re-demonstrating what is already proven. This is
why the architecture deliberately **rejects** Kafka, Flink, Spark and Iceberg (§16.6): rebuilding CasaMotion's
stack at 17 rows/second would weaken the portfolio, because any reviewer who does the arithmetic will see the
mismatch.

---

## 5. Target Users

### 5.1 Primary — Airport / ANSP operations performance analyst

Owns the monthly performance report. Pain: works entirely retrospectively; cannot explain an anomaly weeks
later because the context is gone. Wants: the same metrics, live, with the evidence attached.

**Decisions supported:** whether today is anomalous; which conditions drove it; whether to escalate.

### 5.2 Secondary — Airline NOC duty manager

Pain: sees own flights, not the airport's aggregate state. Wants to know whether inbound delay is
airport-wide (wait it out / expect ATFM) or specific to their operation.

**Decisions supported:** hold or reroute; pre-emptively adjust ground ops for a delayed bank.

### 5.3 Secondary — Network planning analyst

Pain: capacity assumptions derived from monthly averages hide the distribution. Wants per-interval throughput
under specified weather regimes.

**Decisions supported:** declared-capacity review; schedule smoothing.

### 5.4 Explicit non-users

Pilots (not certified, not authoritative), passengers (this is not a flight tracker), and any commercial
consumer (F7 forbids it).

---

## 6. User Workflows

**W1 — Morning baseline (analyst, 5 min).** Open Network Overview → see four airports with current additional
ASMA time vs their seasonal baseline → note EHAM already +4 min at 08:00 → open Airport view → see inbound
demand for the 09:00–10:00 bank is 12 % above normal and ceiling is 1 200 ft → flag for watch.

**W2 — Degradation triage (analyst/NOC, 2 min).** Alert fires: *"EHAM arrival capacity degradation, 3
consecutive intervals."* Open Incident view → evidence panel shows additional ASMA z = +2.8, throughput
z = −1.4, 6 aircraft holding, METAR shows visibility falling to 1 500 m → conclude weather-driven, expect a
regulation, inform crews.

**W3 — Flight context (NOC, 30 s).** Search callsign → trajectory, current phase, distance to 40 NM ring,
observed holding, and the airport's current additional ASMA time as the context for its own delay.

**W4 — Retrospective (analyst, 20 min).** Select yesterday → per-interval throughput and additional ASMA
overlaid with METAR → export the interval table → compare against EUROCONTROL's published daily figure when
it appears weeks later.

**W5 — Trust check (analyst, 5 min).** Open Validation view → see current agreement with OPDI events and the
latest ASMA correlation. **This screen is the product's credibility and is a V1 requirement, not a nicety.**

---

## 7. Scope

### 7.1 In scope for V1

| Area | Included |
|---|---|
| Geography | Bbox lat 49.5–54.5, lon 3.0–8.0. Anchor airports **EHAM, EBBR, EDDL, EDDK** |
| Sources | OpenSky `/states/all`; aviationweather.gov METAR/TAF; OurAirports; OSM aeroways; EUROCONTROL daily+monthly published metrics; OPDI events |
| Processing | Acquisition spool → normalisation → sessionisation → trajectory reconstruction → event inference (lift-off, touchdown, 40 NM crossing, holding) → runway assignment |
| Metrics | Additional ASMA time per arrival; arrival throughput per 15 min; inbound demand; holding count; weather context |
| Detection | Rule + statistical degradation detector with evidence assembly |
| Validation | Tiers A, B, C (§27.2) |
| Delivery | FastAPI read API; 5-screen operator UI; Terraform-managed Azure; Prometheus/Grafana observability; runbooks |

### 7.2 Airport selection rationale

The bbox is 5° × 5° = 25 sq°, the largest that still costs **1 credit** (F3). Each anchor airport's full 40 NM
ASMA ring must fit inside it, since a clipped ring makes ASMA entry undetectable:

| Airport | Position | 40 NM ring extent | Inside bbox |
|---|---|---|---|
| EHAM Amsterdam | 52.31 N, 4.76 E | lat 51.64–52.98, lon 3.67–5.85 | ✅ |
| EBBR Brussels | 50.90 N, 4.48 E | lat 50.23–51.57, lon 3.42–5.54 | ✅ |
| EDDL Düsseldorf | 51.29 N, 6.77 E | lat 50.62–51.96, lon 5.70–7.84 | ✅ |
| EDDK Cologne | 50.87 N, 7.14 E | lat 50.20–51.54, lon 6.08–8.20 | ✅ |

EDDF Frankfurt (8.57 E) is excluded: including it needs a 48 sq° box costing 2 credits, which halves temporal
resolution. Since **event-timing precision is the core contribution**, resolution wins over airport count.
Recorded as ADR-012.

---

## 8. Non-Goals

| Not building | Why |
|---|---|
| A live aircraft map / Flightradar24 or FlightAware clone | Solved, free, and not an operations problem |
| A Power BI or Grafana-only dashboard over an API | The value is in reconstruction and validation, not visualisation |
| Flight-delay prediction from a Kaggle-style tabular dataset | Not real-time, not operational, already saturated |
| Global coverage | ADS-B coverage and ground truth are both regional; global scope would make validation impossible |
| Commercial or safety-critical use | F7 forbids commercial use; nothing here is certified |
| Synthetic-data demonstrations presented as results | Synthetic data appears only in tests (§52) |
| Microservices | One deployable per genuine lifecycle boundary; currently five |
| Departures / taxi-out in V1 | Needs stand inference; arrivals alone is a complete story |
| ML in V1 | §34 explains the deferral |
| Kubernetes in V1 | §46 explains the deferral |

---

## 9. Domain Research

### 9.1 What ADS-B actually provides

Aircraft broadcast position, velocity and identity on 1090 MHz. Ground receivers feed aggregators such as
OpenSky. Consequences that shape the design:

- **Coverage is a function of receiver density, not airline participation.** Low-altitude and surface
  coverage is markedly worse than en-route coverage, because reception is line-of-sight. Surface events
  (pushback, on-block) are therefore much less reliable than airborne events. *This is why V1 does arrivals,
  not turnarounds.*
- **`on_ground` is derived from the aircraft's own surface-position messages** and is noisy near touchdown.
  Detection must not depend on it alone (§30.3).
- **`baro_altitude` is pressure altitude** referenced to 1013.25 hPa, not height above the runway. Converting
  to height above aerodrome requires the local QNH, which we take from METAR. **`geo_altitude` is GNSS
  height** above the WGS84 ellipsoid, not above mean sea level. Both need care; neither is "the altitude".
- **`icao24` identifies an airframe, not a flight.** It is stable but reassignable, and some operators
  transmit anonymised or spoofed addresses.
- **`callsign` is the ATC callsign, not the commercial flight number**, is space-padded, may change in flight,
  and is not unique at an instant.

### 9.2 How arrival performance is actually measured

The **ASMA** (Arrival Sequencing and Metering Area) is a cylinder of 40 NM radius around the airport, of
unlimited height (F10). Additional ASMA time is:

```
additional_asma_time = observed_transit_time − unimpeded_reference_time(entry_sector, aircraft_class, runway)
```

where transit is from ASMA entry to landing. The reference represents the same transit flown without holding
or vectoring. EUROCONTROL estimates it statistically from a reference sample.

This metric is the right target because it isolates **terminal-airspace inefficiency** from schedule padding
and from en-route delay. It is also computable from position data alone — unlike gate delay, which needs
schedules we do not have.

### 9.3 Why not delay against schedule

Delay requires a scheduled time. There is no free, real-time, European schedule source; OAG and Cirium are
commercial. This is not a limitation to apologise for — it actively pushed the project toward a **better**
metric, since additional ASMA time measures what the airport controls, whereas gate delay mostly measures
what the airline scheduled.

### 9.4 What "disruption" means operationally

A **regulation** is an ATFM measure issued by the Network Manager, capping flow into an airport or sector and
issuing slots. Regulation-attributed delay is what F9 publishes daily. Important construct distinction that
constrains our validation:

> An airport can queue heavily **without** a regulation, and can hold a regulation **without** queueing.

Therefore our observed degradation and their attributed delay are *correlated but not identical constructs*.
This is why validation Tier C is correlation-only (§27.2).

---

## 10. Data Source Evaluation

### 10.1 OpenSky Network — primary observation source

| Attribute | Detail |
|---|---|
| **Purpose** | Aircraft state vectors (position, altitude, velocity, track, ground flag) |
| **Provider** | OpenSky Network, non-profit association, Switzerland |
| **Endpoint** | `GET /api/states/all?lamin&lomin&lamax&lomax&extended=1` |
| **Fields** | 18 indexed: `icao24, callsign, origin_country, time_position, last_contact, longitude, latitude, baro_altitude, on_ground, velocity, true_track, vertical_rate, sensors, geo_altitude, squawk, spi, position_source, category` |
| **Auth** | OAuth2 client credentials; 30-min tokens (F1) |
| **Rate limit** | 4 000 credits/day standard; 1 credit per ≤25 sq° request (F2, F3) |
| **Frequency** | Server resolution 5 s authenticated; we poll at 25 s / 60 s (§21.1) |
| **History** | **1 hour maximum via REST (F4).** Archive only via Trino (F6) |
| **Licence** | Non-commercial; CC-BY-SA style attribution (F7) |
| **Quality risks** | Coverage gaps at low altitude; noisy `on_ground`; duplicate/stale vectors; `time_position` may lag `last_contact`; spoofed `icao24` |
| **Reliability risk** | **Hyperscaler IPs may be blocked (F5)** |
| **Fallback** | Residential host (§21.2); adsb.lol secondary post-V1 (F19); gaps recorded explicitly, never interpolated |

*Source: [OpenSky REST API](https://openskynetwork.github.io/opensky-api/rest.html) ·
[rest.rst](https://github.com/openskynetwork/opensky-api/blob/master/docs/free/rest.rst) ·
[Trino](https://openskynetwork.github.io/opensky-api/trino.html) ·
[Terms of use](https://opensky-network.org/about/terms-of-use)*

### 10.1b OpenSky sample archive — **primary historical observation source [NEW in v2.0]**

| Attribute | Detail |
|---|---|
| **Purpose** | Raw historical state vectors — the development, calibration and validation corpus |
| **URL** | `https://s3.opensky-network.org/data-samples/states/YYYY-MM-DD/HH/states_YYYY-MM-DD-HH.csv.tar` |
| **Auth** | **None.** Direct HTTPS, no Trino application, no approval |
| **Cadence** | One full day per week — **Mondays** — extracted the following Tuesday night |
| **Coverage** | **2017-06 → 2022-06-27** [verified by S3 listing] |
| **Resolution** | **10 s** — finer than our 25 s live polling, which enables the cadence-sensitivity analysis |
| **Structure** | 24 hourly files/day; CSV, Avro and JSON variants |
| **Fields** | `time, icao24, lat, lon, velocity, heading, vertrate, callsign, onground, alert, spi, squawk, baroaltitude, geoaltitude, lastposupdate, lastcontact` |
| **Size** | ~60–150 MB/hour; **~2.5 GB/day** (CSV, 2021 traffic) |
| **Licence** | Same OpenSky terms — **non-commercial** (F7) |
| **Quality risks** | Mondays only (F25); ends mid-2022; same ADS-B coverage limitations as the live feed |
| **Role** | **Input to reconstruction** — raw observations, not derived events, so using it is not circular |

**Why this source changes the project.** It removes the *only* structural reason the build needed months. It
supplies real raw observations for dates that OPDI independently covers (F23), so the reconstruction can be
built and externally validated immediately. Field names differ slightly from the REST API
(`baroaltitude` vs `baro_altitude`, `heading` vs `true_track`) — the adapter normalises both into
`CanonicalObservation` (§17b.2), which is precisely why that abstraction exists.

### 10.2 Aviation Weather Center (NOAA/NWS) — weather

| Attribute | Detail |
|---|---|
| **Purpose** | METAR (observed), TAF (forecast), SIGMET |
| **Provider** | US National Weather Service — worldwide coverage incl. European stations |
| **Endpoint** | `https://aviationweather.gov/api/data/metar?ids=EHAM,EBBR,EDDL,EDDK&format=json` |
| **Fields** | Wind dir/speed/gust, visibility, ceiling/cloud layers, temp, dewpoint, altimeter (QNH), wx codes, raw text |
| **Auth** | None |
| **Rate limit** | 100 req/min; ~400 rows/response; gzip cache files preferred (F8) |
| **Frequency** | METAR ~30–60 min, plus SPECI on change; cache files refresh 1–10 min |
| **History** | 30 days via API — **so we archive every observation ourselves from day one** |
| **Licence** | US Government work — public domain |
| **Quality risks** | Missing observations; ceiling absent in CAVOK; units vary by format |
| **Fallback** | Last known observation with an explicit staleness flag; degradation detection continues without weather context, marked reduced-confidence |

*Source: [Data API](https://aviationweather.gov/data/api/)*

### 10.2b Iowa Environmental Mesonet ASOS archive — **historical weather [NEW in v2.0]**

| Attribute | Detail |
|---|---|
| **Purpose** | Historical METAR for the 2022 corpus — aviationweather.gov keeps only 30 days (F8) |
| **Provider** | Iowa State University, Iowa Environmental Mesonet |
| **Endpoint** | `https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py?station=…&data=metar&…` |
| **Auth** | None; **IP-based rate limit** — request politely, cache aggressively |
| **Coverage** | Worldwide airport observations, decades of history |
| **Fields used** | **Raw METAR text**, which we parse ourselves for QNH, wind, visibility and ceiling |
| **Licence** | Public / academic redistribution; attribution as courtesy |
| **Why raw METAR** | We need **QNH** for the altitude correction (§30.2), and parsing the raw text keeps one parser shared between the historical and live paths rather than two divergent ones |
| **Fallback** | NOAA ISD; worst case, run without QNH using `geo_altitude` and flag reduced confidence (A8) |

### 10.3 EUROCONTROL Aviation Intelligence Portal — ground truth

| Attribute | Detail |
|---|---|
| **Purpose** | Authoritative published performance metrics for validation |
| **Datasets used** | **Airport Arrival ATFM Delays** (daily, per airport, by cause, 2019→); **Airport Traffic** (daily IFR arr/dep, 2016→); **ASMA Additional Time** (monthly); **ATFM Slot Adherence** (daily) |
| **Delivery** | CSV / Excel download |
| **Frequency** | Published monthly; daily granularity within the file |
| **Lag** | Weeks — which is precisely the gap AirOps closes |
| **Auth** | None |
| **Licence** | To confirm (A3) |
| **Role** | **Validation only. Never an input to a metric.** Using it as a feature would leak ground truth into the estimator |
| **Quality risks** | Airport sets differ between datasets; post-ops adjusted vs unadjusted variants must not be mixed |

*Source: [ansperformance.eu/data](https://ansperformance.eu/data/) ·
[ASMA indicator doc](https://ansperformance.eu/library/AddASMA_indicator_documentation_mar23.pdf)*

### 10.4 OPDI — independent event benchmark

| Attribute | Detail |
|---|---|
| **Purpose** | Independently-derived flight events for Tier A validation; historical corpus for post-V1 ML |
| **Provider** | EUROCONTROL Performance Review Commission × OpenSky Network |
| **Contents** | 67 M flights, 1.6 B events, 3.2 B measurements; Jan 2022 – Jul 2026 |
| **Events used** | T08 lift-off, T11/T14 40 NM crossings, T17 touchdown, T19 runway vacated |
| **Delivery** | Parquet; flight lists monthly, events/measurements in 10-day files |
| **Coverage** | Europe, SW[-25.87, 26.75] NE[49.66, 70.26] — contains our bbox |
| **Critical caveat** | **Derived from the same OpenSky ADS-B we use.** Agreement is an upper bound on accuracy, not proof of it (§27.3) |

*Source: [opdi.aero/concepts](https://www.opdi.aero/concepts) · [opdi.aero/data](https://www.opdi.aero/data)*

### 10.5 OurAirports — reference data

Airports, **runways (per-threshold lat/lon, heading, length, width, surface, displaced threshold)**, navaids,
frequencies. Public domain, rebuilt nightly (F12). Runway geometry is the input to runway assignment (§30.4).
Quality risk: crowd-maintained, so thresholds are occasionally missing or stale — validated against OSM and
pinned to a versioned snapshot (§26.3).

*Source: [ourairports.com/data](https://ourairports.com/data/)*

### 10.6 OpenStreetMap aeroways — surface geometry

`aeroway=runway|taxiway|apron|aerodrome` polygons under ODbL (F13). Used to bound runway/surface reasoning
and to sanity-check OurAirports thresholds. Extracted once per Geofabrik snapshot, simplified offline with
Shapely, and loaded as ClickHouse polygon dictionaries — **no spatial database required** (§31.4).

### 10.7 Aircraft metadata

OpenSky's aircraft database maps `icao24 → registration, ICAO type designator, operator`. Type designator
yields wake-turbulence category, which is the `aircraft_class` dimension of ASMA reference times (§33.2).
Quality risk: incomplete coverage. Unmatched aircraft fall back to a coarser reference-time grouping rather
than being dropped.

### 10.8 Sources evaluated and rejected

| Source | Why rejected |
|---|---|
| **FAA SWIM SCDS** (near-real-time push, Solace JMS: STDDS surface, TFMS flow, ITWS) | Technically excellent and free, but **US-only**, and eligibility for a non-US individual is unverified. Choosing it would move the project to a region with no free ASMA equivalent |
| **FAA NAS Status XML** (live GDP/ground stops) | US-only. Would be superb event-level ground truth — the strongest argument for a US pivot, and the reason §16.1 evaluates one |
| **EUROCONTROL NM B2B** (live regulations) | Restricted to operational stakeholders (F18). **Its absence is why Tier C is correlation-only** |
| **EUROCONTROL ADRR / DDR2** | Two-year embargo — useless for near-real-time, redundant with OPDI for history |
| **BTS On-Time Performance** | US-only, monthly, schedule-based |
| **FlightAware / FR24 / AviationStack / Aviation Edge** | Commercial licensing; would make the project unreproducible |
| **adsb.lol / airplanes.live** | Kept as post-V1 secondary (F19), not MVP — reliability polish before the core is proven |
| **ADS-B Exchange** | Moved to paid RapidAPI distribution |

---

## 11. Legal / Licensing Constraints

| Source | Licence | Obligation |
|---|---|---|
| OpenSky | Non-commercial; permission required for any for-profit use (F7) | Repo and UI state "research / non-commercial, not for operational use". No hosted service offered to third parties |
| OPDI | EUROCONTROL open data | Attribute OPDI and OpenSky |
| aviationweather.gov | US Government work — public domain | None; set a descriptive User-Agent as requested |
| OurAirports | Public domain | None (attribution as courtesy) |
| OSM | ODbL 1.0 | Attribute; share-alike applies to derived databases — we publish **derived metrics**, not a derived map database |
| EUROCONTROL portal | To confirm (A3) | Until confirmed: cite figures, do not redistribute files |
| adsb.lol | ODbL 1.0 | Attribution + share-alike, same treatment as OSM |

**Personal data.** ADS-B is not personal data for commercial airline flights. However, **general-aviation
aircraft can be linked to individuals via registration**. Mitigation: V1 filters to aircraft with a
commercial-airline operator match or a wake category above Light, and never publishes registrations for
unmatched aircraft. Recorded as a threat-model item (§44.1).

---

## 12. Functional Requirements

Priority: **M** = MVP, **1** = V1, **P** = post-V1.

| ID | Requirement | Pri |
|---|---|---|
| FR-01 | Poll OpenSky `/states/all` for the configured bbox on an adaptive schedule, authenticating via OAuth2 with automatic token refresh | M |
| FR-02 | Append every response durably to a local spool before any processing, with a stated maximum loss bound | M |
| FR-03 | Upload sealed spool segments to object storage idempotently; retain locally until upload is confirmed | M |
| FR-04 | Poll METAR/TAF for anchor airports and archive every observation | M |
| FR-05 | Track and enforce the OpenSky credit budget; degrade cadence before exhausting quota | M |
| FR-06 | Compact raw segments into daily Parquet partitions, deduplicated | M |
| FR-07 | Load reference data (airports, runways, aircraft, OSM polygons) as versioned snapshots | M |
| FR-08 | Sessionise observations into flight legs with stable identifiers | M |
| FR-09 | Reconstruct trajectories with outlier rejection and gap annotation | M |
| FR-10 | Infer lift-off, touchdown, 40 NM ring crossing, holding intervals, each with a confidence and a method version | 1 |
| FR-11 | Assign an arrival runway to each landing | 1 |
| FR-12 | Compute additional ASMA time per arrival, incl. our own unimpeded reference-time model | 1 |
| FR-13 | Compute per-15-minute arrival throughput, inbound demand, holding count per airport | 1 |
| FR-14 | Join weather context to each interval | 1 |
| FR-15 | Detect arrival-capacity degradation and emit one correlated event with evidence | 1 |
| FR-16 | Run Tier A/B/C validation as scheduled jobs and store results as first-class data | 1 |
| FR-17 | Serve a read API for airport state, intervals, flights, events and validation | 1 |
| FR-18 | Provide five operator screens incl. a Validation screen | 1 |
| FR-19 | Support range, airport-scoped and source-scoped backfills, idempotent and restartable | 1 |
| FR-20 | Expose system, data and (later) ML observability metrics | 1 |
| FR-21 | Record provenance class (observed/derived/inferred/predicted) on every operational entity | 1 |
| FR-22 | Nowcast additional ASMA time and throughput at 30/60/90 min | P |
| FR-23 | Ingest a secondary ADS-B source with cross-source dedup | P |
| FR-24 | Compute taxi-out additional time | P |

---

## 13. Non-Functional Requirements

| ID | Requirement | Rationale |
|---|---|---|
| NFR-01 | Acquisition survives process crash, host reboot and network partition, losing at most one poll interval | Data is unbackfillable (F4) |
| NFR-02 | All derived data is reproducible from raw by re-running the pipeline | Raw is the only irreplaceable asset |
| NFR-03 | Every pipeline stage is idempotent under retry and re-run | Backfill/online safety (§50) |
| NFR-04 | **€0 recurring personal spend**, structurally enforced | Hard user constraint (F15) |
| NFR-05 | Full local development with no cloud dependency | Cloud is for durability and demonstration, not for the inner loop |
| NFR-06 | All cloud resources are created by Terraform; no console configuration | IaC learning objective |
| NFR-07 | No long-lived secret is stored in the repository or a container image | Security baseline |
| NFR-08 | Every operational number is traceable to raw observations and a method version | Credibility |
| NFR-09 | The system degrades gracefully and visibly when a source is unavailable | §49 |
| NFR-10 | One engineer can deploy, operate and debug it | Single-maintainer reality |
| NFR-11 | UTC everywhere internally; local time only at the presentation edge | §9, ADR-008 |

---

## 14. SLOs / SLIs

Chosen to be **realistic for a single engineer on residential infrastructure**. No 99.99 % claims.

| SLO | SLI | Target | Window | Why it matters |
|---|---|---|---|---|
| **Acquisition completeness** | successful polls ÷ scheduled polls | **≥ 99 %** | rolling 24 h | The one irreversible failure. A missed poll is data destroyed |
| **Spool durability** | sealed segments uploaded ÷ sealed segments created | **100 %** | rolling 7 d | Anything less means silent permanent loss |
| **Raw freshness** | age of newest object in Blob | **≤ 30 min** | continuous | Bounds exposure to local disk failure |
| **Derived freshness** | wall clock − latest completed interval | **≤ 10 min** | during processing windows | Below the ~15 min at which an operator would stop trusting it |
| **API availability** | successful ÷ total requests | **≥ 99 %** | rolling 30 d | Single instance; honest for the topology |
| **API latency** | p95, airport-state endpoint | **≤ 500 ms** | rolling 7 d | Interactive feel |
| **API latency** | p95, trajectory endpoint | **≤ 1 500 ms** | rolling 7 d | Larger payload |
| **Pipeline success** | `run_ledger` rows with `status='ok'` ÷ total | **≥ 95 %** | rolling 7 d | Allows for source flakiness without hiding rot |
| **Credit safety** | days quota exhausted before 23:00 UTC | **0** | rolling 30 d | Exhaustion means blind hours |

Explicit non-SLO: **detection latency has no SLO in V1**, because no accessible ground truth can measure it
(F18). Adding one would be unfalsifiable.

---

## 15. Data Volumes and Workload Assumptions

All values are **[estimate — Phase 0 must measure]** unless marked otherwise.

| Quantity | Estimate | Derivation |
|---|---|---|
| Concurrent aircraft in bbox, peak | 400–900 | A4 |
| Concurrent aircraft, daily mean | ~450 | A4 |
| Polls per day | **2 952** [computed] | 18 h ÷ 25 s = 2 592; 6 h ÷ 60 s = 360 |
| Credits per day | **2 952 of 4 000** [computed] | 1 credit per poll (F3); 1 048 reserve |
| State vectors per day | ~1.33 M | 2 952 × ~450 |
| Mean rate | **~15 rows/s** | 1.33 M ÷ 86 400 |
| Peak rate | ~36 rows/s | 900 ÷ 25 s |
| Raw NDJSON per day | ~240 MB | ~180 B/record |
| Raw zstd per day | ~48 MB | ~5:1 |
| Parquet+zstd per day | ~40 MB | columnar, ~30 B/row |
| Blob growth per year | ~15 GB | 40 MB × 365 |
| Blob cost at 15 GB | **~$0.27/mo** [list price] | $0.018/GB/mo hot LRS |
| Segments per day | ~96 | 15-min rotation |
| Blob write ops per month | ~2 900 | vs **~88 000 if one object per poll** — the anti-pattern §23.2 exists to avoid |
| METAR records per day | ~200 | 4 airports × ~50 incl. SPECI |
| Arrivals per day, 4 airports | ~1 400 | published movement statistics |
| ClickHouse on-disk, 1 yr | ~25 GB | with a 90-day raw-observation TTL, far less |

**The load-bearing conclusion:** ~15 rows/second sustained. This is the number that justifies rejecting every
distributed technology in §16.6. It is small enough that a single process, a single database and a single host
are the *correct* engineering answer, not a compromise.

---

## 16. Architecture Alternatives

### 16.1 Region: Europe vs United States

| Criterion | Europe | United States |
|---|---|---|
| ADS-B coverage | Densest OpenSky receiver network | Good, thinner in the west |
| Real-time operational feed | None accessible (F18) | **Excellent** — SWIM SCDS + NAS Status, free |
| Free daily airport ground truth | **Yes** (F9) | Partial; BTS is monthly and schedule-based |
| Published metric to reimplement | **Yes — ASMA (F10)** | No free equivalent |
| Independent event benchmark | **Yes — OPDI (F11)** | None |
| Eligibility for the engineer | Unrestricted | SCDS eligibility unverified for a non-US individual |

**Selected: Europe.** The US has better *inputs*; Europe has better *ground truth*. For a project whose thesis
is "externally validated reconstruction", ground truth wins decisively. A US build would have richer feeds and
no way to prove it was right.

### 16.2 Acquisition host

| Option | Recurring cost | IP-block risk (F5) | Execution model | Verdict |
|---|---|---|---|---|
| **Residential always-on host** (Pi/mini-PC/old laptop) | **€0** cloud; ~€1–3/mo electricity | **None** — residential IP is what OpenSky expects | Long-lived process, local disk for the spool, full control | **Selected** |
| **Azure Functions, Consumption** | **€0** — 88 560 exec/mo ≪ 1 M free; ~11 000 GB-s ≪ 400 000 free | **High, unverified** | Timer trigger (6-field NCRONTAB supports seconds); storage-lease singleton; cold starts skew cadence; no local disk, so the spool must be Append Blobs | **Selected as fallback**, gated on G1 |
| **Azure VM B2pts v2** | **~$11.4/mo** [list price] — exhausts $100 credit in ~8.7 months | High, unverified | Best control, worst cost | **Rejected for continuous use**; retained for bursts |
| **Azure Container Apps, min-replica 1** | ~$10–15/mo — idle billing exceeds the free grant | High | Scale-to-zero is worthless for a poller | **Rejected** |

This is the decision most people would get wrong. The instinct is "always-on means cloud". But F5 means the
cloud is the *less reliable* place to run this particular client, and F15/NFR-04 mean it is also the more
expensive one. **A €35 single-board computer on a home connection is the correct engineering answer.**

### 16.3 Analytical + serving engine

| Criterion | ClickHouse | DuckDB | TimescaleDB | Azure Data Explorer |
|---|---|---|---|---|
| Continuous inserts + concurrent serving | ✅ | ❌ single-writer | ✅ | ✅ |
| Time-ordered scans at this size | ✅ MergeTree | ✅ | ✅ | ✅ |
| Incremental rollups | ✅ materialised views | ❌ | ✅ continuous aggregates | ✅ |
| Retention | ✅ TTL | ❌ manual | ✅ | ✅ |
| Geo functions | ✅ (F20) | ✅ spatial ext. | ✅ PostGIS | ✅ |
| Cost | free OSS | free | free OSS | **paid, always-on** |
| Learning value for this engineer | **high — new** | medium | low (Postgres known) | low, and vendor-specific |

**Selected: ClickHouse**, with **DuckDB for ad-hoc analysis and validation notebooks**, where its zero-ops
single-file model is genuinely better.

> **Stated plainly, per review:** ClickHouse is selected for **analytical and time/geospatial workload fit**
> (MergeTree ordering, materialised rollups, TTL, `greatCircleDistance` / `pointInPolygon` / `geoToH3`) **and
> for learning value**. It is **not** selected because the ingestion rate demands distributed scale — at ~15
> rows/second it emphatically does not. PostgreSQL would also work; ClickHouse is chosen because the
> *analytical* access patterns (scan-heavy interval aggregation over hundreds of millions of rows) fit it
> better, and because it teaches a columnar model the engineer does not yet have.

### 16.4 Raw storage

| Option | Verdict |
|---|---|
| **Hive-partitioned Parquet on Azure Blob** | **Selected.** Immutable, replayable, ~$0.27/mo at 15 GB, trivially readable by DuckDB, ClickHouse and pandas |
| Iceberg on Blob | Rejected: catalog + maintenance overhead for zero benefit at 15 GB/yr, and **no learning gain** — already demonstrated in Veritas |
| Delta Lake | Rejected: same, plus weaker non-Spark tooling |
| ClickHouse as the only store | Rejected: conflates the immutable record with the mutable serving layer. If a reconstruction bug is found, raw must survive independently |

### 16.5 Orchestration **[REVISED — no orchestrator in V1]**

| Option | Verdict |
|---|---|
| **Explicit CLI + Make + `run_ledger` table** | **SELECTED for V1 (ADR-020).** Zero integration cost, zero new concepts, and it still delivers the four properties that actually mattered — idempotent, observable, restartable, auditable |
| Dagster | **Post-V1.** Genuinely the right long-term choice (partitioned assets make backfill first-class), but it is *already mastered*: it would consume integration hours and teach nothing new. Deferred deliberately |
| Airflow | Rejected: heavier, weaker partition semantics, also already known |
| K8s CronJobs | Rejected: no K8s in V1 (§46) |

**Why an orchestrator is not needed at this size.** V1 runs ~8 commands over ~3 date partitions, invoked by
hand during an intensive build. The scheduler's value — dependency resolution across many partitions, retries,
lineage UI — has no load to bear yet.

What genuinely mattered is preserved by a single table:

```sql
CREATE TABLE run_ledger (
    run_id UUID, command LowCardinality(String), partition_key String,
    method_version LowCardinality(String), started_at DateTime64(3,'UTC'),
    finished_at Nullable(DateTime64(3,'UTC')), status Enum8('running'=1,'ok'=2,'failed'=3),
    rows_in UInt64, rows_out UInt64, rows_quarantined UInt64, notes String
) ENGINE = MergeTree ORDER BY (command, partition_key, started_at);
```

| Property | Source in V1 |
|---|---|
| **Idempotent** | Deterministic IDs (UUIDv5) + `ReplacingMergeTree` — **never the scheduler** |
| **Observable** | `run_ledger` rows + Prometheus metrics |
| **Restartable** | Commands are partition-scoped; re-run one day |
| **Auditable** | `method_version` + `processed_at` on every derived row |

Note that idempotency was **never** an orchestrator property here — it comes from deterministic identity and
the table engine. Recognising which guarantees actually came from the tool, and which came from the data
model, is why the tool can be removed without losing them.

### 16.5b Bulk data representation **[NEW — ADR-021]**

| Option | Verdict |
|---|---|
| **Pydantic model per row** | **Rejected for bulk.** ~5 M rows/corpus-day × ~5–10 µs ≈ 30–60 s and ~10× memory, **per iteration** of a loop run dozens of times while tuning algorithms |
| **Arrow / Polars columnar batches** | **SELECTED for bulk.** Vectorised parse, filter, cast, dedup and sessionisation; seconds instead of minutes; `insert_arrow` to ClickHouse with no intermediate CSV |
| Pandas | Rejected: no lazy/streaming engine, higher memory, weaker typing |

**Pydantic is retained where it is genuinely good** — as the *contract*: the human-readable definition of
truth, API request/response models, configuration, and validation of a random sample (default 1 000 rows per
file) plus every row failing a vectorised plausibility check.

One schema, two representations, **kept honest by `test_schema_parity`** asserting the Pydantic model and the
Arrow schema agree on names, types and nullability.

**The vectorise/readable boundary:**

| Stage | Volume | Representation |
|---|---|---|
| Parse, bbox filter, dedup, sort, plausibility, **sessionisation** | millions of rows | **Polars / Arrow** |
| Touchdown, ASMA entry, runway, holding, confidence | **hundreds of rows per leg** | **Plain Python + `NamedTuple`** |

> **Vectorise the volume; keep the intelligence readable.** Both halves remain pure functions — data in, data
> out, no I/O — so both stay unit-testable in milliseconds. Vectorising per-leg event detection would obscure
> the most interesting code in the project for no measurable gain.

Neither Arrow nor Polars is a *platform*: no server, no ops, no deployment surface. Polars is built on Arrow,
so this is one ecosystem, not two dependencies.

### 16.6 Technologies deliberately rejected

| Technology | Why it is not here |
|---|---|
| **Kafka / Redpanda** | A broker decouples producers from consumers at rates or fan-outs that stress direct coupling. At ~15 rows/s with one producer and one consumer, it adds an always-on stateful service and a failure mode in exchange for nothing. **The spool file is the durability mechanism, and it is simpler and stronger for this shape** |
| **Flink** | Stateful stream processing for high-volume, low-latency windows. Our windows are minutes wide over hundreds of rows; Python does it in milliseconds |
| **Spark** | Distributed batch. A day of data is ~40 MB — one file, one process |
| **Iceberg** | See §16.4 |
| **Graph database** | There is no graph query. Delay propagation post-V1 would be a candidate; today it would be an unused dependency |
| **Vector DB / LLM / RAG** | No semantic-retrieval problem exists. Adding one would be pure résumé decoration |
| **Microservices** | Five deployables, each at a genuine lifecycle boundary (§19). Splitting further multiplies operations for one engineer |
| **Kubernetes (V1)** | §46 |
| **ML (V1)** | §34 |

---

## 17. Architecture Decision

**AirOps splits on recoverability, not on tiers.**

The organising principle follows directly from F4 — state vectors cannot be backfilled:

- **Irreplaceable and always-on:** acquisition only. A poller, a durable spool, an uploader. Nothing else.
  It runs where it is most reliable and cheapest, which — given F5 — is a residential host, not a cloud VM.
- **Recomputable and interruptible:** everything else. Normalisation, reconstruction, metrics, detection, API,
  UI. All can stop for a week and be re-derived from raw with identical results.

Every other decision follows. Raw storage is immutable because it is the only irreplaceable asset. Processing
is idempotent because it will be re-run many times. The cloud is used for **durability and demonstration**,
not for the inner loop, which keeps recurring spend at €0.

The classic Bronze/Silver/Gold framing is rejected in favour of naming layers for what they *are*
(§23), because "Bronze" does not tell a reader that this layer must never be mutated.

---

## 17b. Dual-Path Architecture and the Canonical Observation Model **[NEW in v2.0]**

### 17b.1 The problem this solves

v1.0 coupled two things that should never have been coupled: **acquiring live data** and **having data to
develop and validate against**. That coupling put 60 days of waiting on the critical path.

v2.0 separates them:

| Path | Purpose | Source | Timeline |
|---|---|---|---|
| **Historical** | Development, calibration, **validation** | OpenSky sample archive (F21) + OPDI + EUROCONTROL + IEM METAR | Available immediately |
| **Live** | Demonstrates durable acquisition as a capability | OpenSky REST + WAL spool | Runs in parallel, on nobody's critical path |

### 17b.2 The canonical observation model

Both paths converge on **one schema**, and every algorithm downstream operates only on that schema.

```mermaid
flowchart TB
    subgraph SRC["Sources — the only source-aware code is the adapter layer"]
        S1["OpenSky sample archive<br/>25 Mondays · 10 s · 2022"]
        S2["OpenSky REST live<br/>OAuth2 · 25 s"]
        S3["IEM METAR archive<br/>2022"]
        S4["aviationweather METAR<br/>live"]
    end

    subgraph AD["Adapter layer"]
        A1["OpenSkySampleAdapter"]
        A2["OpenSkyLiveAdapter<br/>+ WAL spool"]
        A3["IemMetarLoader"]
        A4["AwcMetarLoader"]
    end

    CANON[("CanonicalObservation<br/>source-tagged, source-agnostic")]

    subgraph PROC["Processing — MUST NOT branch on source"]
        P1["Sessionisation"]
        P2["Trajectory reconstruction"]
        P3["Event inference"]
        P4["Airport metrics"]
    end

    subgraph GT["Ground truth — validation only, never an input"]
        G1["OPDI events"]
        G2["EUROCONTROL daily + monthly"]
    end

    VAL["Validation A / B1 / B2 / C"]

    S1 --> A1 --> CANON
    S2 --> A2 --> CANON
    S3 --> A3 --> CANON
    S4 --> A4 --> CANON
    CANON --> P1 --> P2 --> P3 --> P4
    P3 --> VAL
    P4 --> VAL
    G1 --> VAL
    G2 --> VAL
```

### 17b.3 The invariant, and how it is enforced

> **No code downstream of `CanonicalObservation` may branch on `source`.**

`source` exists for provenance, lineage and filtering — never for logic. Enforcement is mechanical, not
cultural:

1. **Equivalence test.** The same observation sequence is tagged `opensky_sample` and `opensky_live` and run
   through full reconstruction. Outputs must be identical apart from the provenance columns. This test *is*
   the architecture's proof.
2. **Import linter.** `airops/core/` may not import from `airops/adapters/`, `airops/storage/` or
   `airops/pipelines/`. Algorithms cannot reach infrastructure even by accident.
3. **Pure functions.** Every algorithm in `core/` takes data and returns data — no I/O, no clock, no
   database. Unit-testable in milliseconds; explainable without reference to infrastructure.

### 17b.4 Why this is the right design regardless of the 7-day constraint

It would be fair to ask whether this is deadline-driven expediency. It is not:

- **Source substitutability** is a genuine reliability property. When adsb.lol is added post-V1, it is one
  new adapter and zero algorithm changes.
- **Deterministic reprocessing** falls out for free — the same code path replays history and processes live
  data, so a bug found in live data is reproducible against an archive.
- **The equivalence test** is a strong regression guard that most pipelines lack entirely.

The 7-day constraint did not invent this design. It made its value obvious sooner.

### 17b.5 Historical replay

Two distinct capabilities, deliberately kept separate:

| Capability | Mechanism | Purpose | Status |
|---|---|---|---|
| **Deterministic reprocessing** (`--speed max`) | Run the pipeline over a date range | Backfills, algorithm-change evaluation, tests, demos | **V1 — required.** Free: it is just the pipeline |
| **Paced replay** (`--speed 1/10/60`) | Advance a **virtual clock**; the API serves state relative to it | Animated demos, UI development under load | **POST-V1**, unless core work finishes early |

**Only `--speed max` is a V1 requirement.** It carries the properties that matter — determinism,
reproducibility, algorithm-change evaluation — and costs nothing beyond the pipeline that already exists.
Paced replay is demo polish: real value, but not evidence of engineering.

Were paced replay built, it would advance a **virtual clock** rather than emit at wall-clock-scaled rates,
keeping it deterministic and debuggable — the same reason event time and processing time are separated
everywhere else in this design.

**Labelling requirement:** replay is always presented as **"REPLAY OF REAL HISTORICAL DATA"**, never as live,
and never as simulation. It is real observations moving through the real pipeline on a compressed clock.

---

## 18. Final System Architecture

```mermaid
flowchart TB
    subgraph EXT["External sources"]
        OS["OpenSky REST<br/>OAuth2, 4000 credits/day<br/>1h history max"]
        AWC["aviationweather.gov<br/>METAR / TAF"]
        REF["OurAirports + OSM<br/>reference data"]
        GT["EUROCONTROL published<br/>+ OPDI events"]
    end

    subgraph EDGE["Acquisition — always-on, residential host"]
        POLL["Poller<br/>adaptive cadence"]
        SPOOL[("Spool WAL<br/>append + fsync<br/>CRC framed")]
        UP["Uploader<br/>idempotent"]
    end

    subgraph CLOUD["Azure — durability only"]
        BLOB[("Blob / ADLS Gen2<br/>immutable raw zone")]
        KV["Key Vault"]
    end

    subgraph LOCAL["Processing — local, interruptible"]
        DAG["airops CLI<br/>+ run_ledger"]
        NORM["Normalise + compact<br/>Polars / Arrow"]
        RECON["Trajectory reconstruction<br/>+ event inference"]
        METR["Metrics: ASMA,<br/>throughput, demand"]
        DET["Degradation detector"]
        VAL["Validation A / B / C"]
        CH[("ClickHouse<br/>serving + analytics")]
    end

    subgraph SERVE["Delivery"]
        API["FastAPI read API"]
        UI["Operator UI — 5 screens"]
        OBS["Prometheus + Grafana"]
    end

    OS --> POLL
    AWC --> POLL
    POLL --> SPOOL --> UP --> BLOB
    KV -.credentials.-> POLL
    REF --> DAG
    GT --> VAL

    BLOB --> DAG
    DAG --> NORM --> RECON --> METR --> DET
    NORM --> CH
    RECON --> CH
    METR --> CH
    DET --> CH
    CH --> VAL --> CH
    CH --> API --> UI
    DAG -.metrics.-> OBS
    API -.metrics.-> OBS
    POLL -.metrics.-> OBS
```

---

## 19. Component Responsibilities

| Component | Responsibility | Deployable | Failure impact |
|---|---|---|---|
| **Poller** | OAuth2 token lifecycle; adaptive scheduling; credit accounting; HTTP with timeout/retry/backoff/circuit-breaker; hand every response to the spool before anything else | `airops-collector` | **Permanent data loss.** Highest-criticality component |
| **Spool (WAL)** | Append-and-fsync framed records; rotate on size/time; seal; survive crash | in `airops-collector` | Loss bounded by §22.3 |
| **Uploader** | Compress, PUT with deterministic name, verify MD5, checkpoint, delete after grace | in `airops-collector` | Delayed durability; local disk holds ~640 days of backlog |
| **Weather collector** | METAR/TAF poll + archive | in `airops-collector` | Degradation events lose weather context and are flagged reduced-confidence |
| **Normaliser** | Raw → canonical Arrow batches; dedup; plausibility filter; quarantine | `airops ingest` | Downstream stalls; re-runnable |
| **Reconstructor** | Vectorised sessionisation into legs; outlier rejection; gap annotation | `airops reconstruct` | Events stall; re-runnable |
| **Event inference** | Touchdown, ASMA entry, runway assignment, confidence — per-leg, plain Python | `airops events` | Metrics stall; re-runnable |
| **Calibrator** | Reference times from the corpus → versioned `reference_corpus` | `airops calibrate` | ASMA cannot be computed; re-runnable |
| **Metric engine** | Additional ASMA; throughput; demand; weather join | `airops metrics` + dbt | Stale metrics |
| **Validator** | Tier A / B1; writes results as data | `airops validate` | Credibility screen goes stale |
| **Run ledger** | Records every command: partition, `method_version`, status, row counts | ClickHouse table | Loss of auditability only |
| **API** | Read-only query surface over ClickHouse | `airops-api` | UI down; pipeline unaffected |
| **UI** | Three operator screens | `airops-ui` | Cosmetic |
| **ClickHouse** | Serving + analytics | `clickhouse` | API down; **rebuildable from raw** |

*(v1.0 listed a Dagster orchestrator here. **Removed in V1** — ADR-020. Each stage is now an explicit CLI
command; the guarantees it provided came from deterministic IDs and `ReplacingMergeTree`, not the scheduler.)*

**Design rule:** the collector shares no library, database or runtime with anything else. It must be able to
run when every other component is broken.

---

## 20. End-to-End Data Flow

```mermaid
flowchart LR
    A["OpenSky<br/>HTTP 200"] --> B["Frame + CRC"]
    B --> C["Append to open segment"]
    C --> D["fsync"]
    D --> E{"32 MB or<br/>15 min?"}
    E -- no --> A
    E -- yes --> F["Seal segment"]
    F --> G["zstd compress"]
    G --> H["PUT to Blob<br/>deterministic name"]
    H --> I{"MD5 verified?"}
    I -- no --> G
    I -- yes --> J["Write checkpoint"]
    J --> K["Delete local after 24h"]

    H --> L["airops ingest --day"]
    L --> M["Decode + dedup on<br/>icao24, time_position"]
    M --> N["Plausibility filter"]
    N --> O["Parquet, 1 file/day"]
    O --> P["ClickHouse obs_state_vector"]
    P --> Q["Sessionise into legs"]
    Q --> R["Event inference"]
    R --> S["ASMA + throughput"]
    S --> T["Degradation detection"]
    T --> U["API + UI"]
    S --> V["Validation A/B/C"]
```

Time semantics carried at every step (§9.1, ADR-008):

| Timestamp | Meaning | Source |
|---|---|---|
| `time_position` | When the aircraft's position was valid | **Event time — the canonical one** |
| `last_contact` | Last message from the aircraft | OpenSky |
| `poll_requested_at` | When we issued the request | Collector |
| `poll_received_at` | When the response arrived | Collector — **ingestion time** |
| `processed_at` | When a derived record was computed | Pipeline — **processing time** |
| `method_version` | Algorithm version producing it | Pipeline |

All UTC, all `DateTime64(3)`. Local time exists only in UI rendering.

---

## 21. Real-Time Processing Strategy

### 21.1 Adaptive cadence and the credit budget

```
Daytime  05:00–23:00 UTC (18 h) @ 25 s → 64 800 / 25 = 2 592 polls
Night    23:00–05:00 UTC ( 6 h) @ 60 s → 21 600 / 60 =   360 polls
                                          Total       = 2 952 credits/day
                                          Reserve     = 1 048 credits/day
```

The reserve absorbs retries, `/flights/*` reconciliation and manual investigation. A **credit governor**
tracks spend against a linear-in-time budget line and degrades cadence (25 s → 40 s → 60 s) if projected to
exhaust before 23:00 UTC, rather than going blind (SLO: zero exhaustion days).

*A previous revision of this plan proposed 20 s daytime. That is 3 240 + 360 = 3 600 credits/day, leaving only
400 in reserve — too thin. Phase 0 measures the real trade between cadence and event-timing accuracy
(§30.6) and may tune this.*

### 21.2 Where it runs, and the gate that decides

```mermaid
flowchart TD
    G1{"Phase-0 Gate G1<br/>200 authenticated calls from an Azure IP over 24 h"}
    G1 -- "≥99% HTTP 200,<br/>no block pattern" --> AZ["Azure Functions Consumption<br/>is permitted as fallback"]
    G1 -- "any 403 / block pattern" --> RES["Residential host only"]
    AZ --> PRIMARY["Primary remains the residential host<br/>Functions is failover"]
    RES --> PRIMARY
    PRIMARY --> BLOB[("Azure Blob<br/>durable raw copy<br/>in every branch")]
```

**Until G1 passes, Azure-hosted acquisition is forbidden.** G1 failing costs the project nothing — it only
decides where a ~40-line poller runs. The durable raw copy lands in Blob either way, because home disk failure
would otherwise be total loss.

**Credentialing a non-Azure collector.** Managed Identity is unavailable outside Azure. The collector uses a
**user-delegation SAS**: write-only, single container, ≤7-day expiry, minted by a service principal and
refreshed on a schedule. This is a *better* transferable lesson than Managed Identity, because it forces
explicit reasoning about scope, expiry and rotation rather than hiding them.

### 21.3 What "near-real-time" concretely means

| Stage | Target latency |
|---|---|
| Aircraft broadcast → OpenSky state vector | 5–15 s (not ours to control) |
| State vector → our spool | ≤ 25 s (cadence) |
| Spool → Blob | ≤ 15 min (rotation) |
| Blob → ClickHouse observations | ≤ 5 min (micro-batch) |
| Observations → interval metrics | ≤ 5 min |
| **End-to-end, broadcast → visible metric** | **≤ 10 min typical, ≤ 25 min worst case** |

That is the definition of "near-real-time" wherever this document uses the phrase — always as
**≤ 10 min typical, ≤ 25 min worst case, broadcast to visible metric**. Any other use of the term elsewhere
should be read as referring back to this table, and the CI honesty check (§47.1) flags it in the README if it
appears without an adjacent figure.

### 21.4 Micro-batch, not streaming

On the live path, a periodic `airops ingest --since <watermark>` run reads segments newer than the last
watermark and processes them. This is chosen because event inference needs a *trailing window* — touchdown
cannot be confirmed until subsequent observations exist. A record-at-a-time stream processor would have to
buffer for the same window and gain nothing at 15 rows/second.

In V1 that run is invoked by `cron` or by hand; post-V1 it becomes a Dagster schedule. The processing
semantics are identical either way — which is the point of ADR-020.

---

## 22. Acquisition Spool — Durability Design

### 22.1 Why not one file per poll

2 952 polls/day would produce >1 M objects/year of a few hundred KB each: object listing becomes the
bottleneck, per-object metadata dominates, Parquet footers cost more than the data, and Blob write operations
rise from ~2 900/month to ~88 000/month. Small-file proliferation is the classic failure of naive ingestion
and is designed out from the start.

### 22.2 Design

Record framing, appended to the open segment:

```
┌────────────┬────────────┬─────────────────────┐
│ len uint32 │ crc32 u32  │ NDJSON payload      │
└────────────┴────────────┴─────────────────────┘
```

| Aspect | Rule |
|---|---|
| Durability | `fsync` after each poll's append |
| Rotation | 32 MB **or** 15 min, whichever first; `open/ → sealed/` |
| Object name | `raw/opensky/states/dt=YYYY-MM-DD/hour=HH/seg-<seq>-<uuid>.ndjson.zst` — deterministic in `seq` |
| Upload | zstd → PUT → verify Content-MD5 → append to checkpoint → delete local after 24 h grace |
| Idempotency | Deterministic names mean a re-upload after a crash overwrites byte-identically |
| Recovery | On boot: truncate the open segment to the last CRC-valid frame, seal it, re-upload every sealed segment absent from the checkpoint |
| Backpressure | Blob unreachable → segments accumulate. At ~48 MB/day, a 32 GB disk holds **~640 days**. Alert at 80 % disk. **Raw is never deleted to reclaim space** |

### 22.3 Stated loss bounds — a contract, not an aspiration

| Failure | Maximum loss |
|---|---|
| Process crash | **≤ 1 poll interval** (≤25 s day, ≤60 s night), and only if it dies between HTTP response and fsync |
| Host power loss | Same — sealed and fsynced data survives on disk |
| Local disk loss | **≤ 1 rotation window (≤15 min)** of not-yet-uploaded data |
| Blob outage | **0**, until local disk fills (~640 days) |
| OpenSky outage | Unrecoverable by definition — the data never existed for us. Recorded as an explicit gap (§27.4), never interpolated |

`airops_acquisition_gap_seconds_total` is a first-class metric, and gaps are rendered on every chart. **The
system shows its holes.**

---

## 23. Storage Strategy

### 23.1 Layers, named for what they are

| Layer | Purpose | Technology | Format | Partitioning | Update semantics | Retention | Consumers |
|---|---|---|---|---|---|---|---|
| **Spool** | Crash-safe landing | Local disk | framed NDJSON | segment seq | append-only | 24 h post-upload | Uploader |
| **Raw immutable** | The irreplaceable record | Azure Blob | zstd NDJSON → Parquet | `dt=`/`hour=` | **write-once, never mutated** | **indefinite** | Compaction, replay, audit |
| **Observations** | Typed, deduped, filtered | ClickHouse `MergeTree` | columnar | `toYYYYMMDD(time_position)` | insert-only; dedup on merge | **90 days TTL** (rebuildable from raw) | Reconstruction, analysis |
| **Reconstructed** | Legs, events, trajectories | ClickHouse `ReplacingMergeTree` | columnar | month | upsert by `(id, method_version)` | 2 years | Metrics, API |
| **Operational metrics** | Intervals, ASMA, detections | ClickHouse `MergeTree` + MVs | columnar | month | insert + versioned recompute | indefinite (small) | API, UI, validation |
| **Reference** | Airports, runways, aircraft, polygons | ClickHouse dictionaries | dictionary | — | versioned snapshot replace | all versions kept | Everything |
| **Validation** | Tier A/B/C results | ClickHouse | columnar | month | insert-only | indefinite | Validation screen, README |

Only three of these existed as "layers" in the naive Bronze/Silver/Gold model; splitting reference and
validation out is deliberate, because both have different mutation semantics and different owners.

### 23.2 Why raw keeps NDJSON *and* Parquet

Raw NDJSON segments are the *literal* bytes received, preserving the source's exact representation for audit
and for reprocessing under a fixed schema-drift bug. Daily Parquet is a *derived* compaction, deletable and
rebuildable. Conflating them would mean a schema decision made today constrains reprocessing forever.

---

## 24. Data Modeling

### 24.1 Entity classes — the provenance model

Every operational entity carries a `provenance_class`. This is enforced at the schema level, not a convention.

| Class | Definition | Examples |
|---|---|---|
| **Observed** | Directly supplied by a source | state vector position, METAR visibility |
| **Derived** | Deterministic computation from observed | distance to airport, transit duration |
| **Inferred** | Estimated by an algorithm with uncertainty | touchdown time, runway assignment, holding interval |
| **Predicted** | Output of a statistical/ML model | post-V1 nowcasts |
| **Reference** | External master data | airport, runway, aircraft type |

Every inferred or predicted record additionally carries `method_version`, `confidence` and `inputs_hash`.

### 24.2 Core entities

```mermaid
erDiagram
    AIRPORT ||--o{ RUNWAY : has
    AIRPORT ||--o{ WEATHER_OBS : observed_at
    AIRPORT ||--o{ AIRPORT_INTERVAL : aggregates
    AIRCRAFT ||--o{ FLIGHT_LEG : flies
    FLIGHT_LEG ||--o{ STATE_OBSERVATION : composed_of
    FLIGHT_LEG ||--o{ FLIGHT_EVENT : produces
    FLIGHT_LEG ||--o| ARRIVAL_ASMA : yields
    RUNWAY ||--o{ ARRIVAL_ASMA : landed_on
    AIRPORT_INTERVAL ||--o{ OPERATIONAL_EVENT : triggers
    OPERATIONAL_EVENT ||--o{ EVENT_EVIDENCE : supported_by
```

---

## 25. Example Schemas

### 25.1 Raw state observation (Blob → ClickHouse)

```sql
CREATE TABLE obs_state_vector
(
    icao24            LowCardinality(String),
    time_position     DateTime64(3, 'UTC'),        -- canonical event time
    last_contact      DateTime64(3, 'UTC'),
    callsign          LowCardinality(String),      -- trimmed; '' when absent
    longitude         Float64,                     -- WGS84
    latitude          Float64,
    baro_altitude_m   Nullable(Float32),           -- pressure altitude, 1013.25 ref
    geo_altitude_m    Nullable(Float32),           -- GNSS, WGS84 ellipsoid
    on_ground         UInt8,
    velocity_ms       Nullable(Float32),
    true_track_deg    Nullable(Float32),
    vertical_rate_ms  Nullable(Float32),
    squawk            LowCardinality(String),
    position_source   Enum8('adsb'=0,'asterix'=1,'mlat'=2,'flarm'=3),
    category          UInt8,
    source            LowCardinality(String) DEFAULT 'opensky',
    poll_requested_at DateTime64(3, 'UTC'),
    poll_received_at  DateTime64(3, 'UTC'),        -- ingestion time
    segment_id        String,                      -- provenance to the spool segment
    provenance_class  Enum8('observed'=1) DEFAULT 'observed'
)
ENGINE = MergeTree
PARTITION BY toYYYYMMDD(time_position)
ORDER BY (icao24, time_position)
TTL toDateTime(time_position) + INTERVAL 90 DAY   -- rebuildable from Blob
SETTINGS index_granularity = 8192;
```

`ORDER BY (icao24, time_position)` is chosen because the dominant access pattern is *"all observations for
one aircraft over a window"* — the sessionisation query. Interval aggregation scans by partition, which the
partition key already serves.

### 25.2 Flight leg

```sql
CREATE TABLE flight_leg
(
    leg_id            UUID,
    icao24            LowCardinality(String),
    callsign_mode     LowCardinality(String),      -- most frequent, not authoritative
    callsign_variants Array(String),
    first_seen        DateTime64(3, 'UTC'),
    last_seen         DateTime64(3, 'UTC'),
    n_observations    UInt32,
    max_gap_s         UInt32,                      -- largest hole; drives confidence
    coverage_ratio    Float32,                     -- observed ÷ expected samples
    adep_icao         Nullable(String),            -- inferred
    ades_icao         Nullable(String),            -- inferred
    ades_confidence   Float32,
    aircraft_type     Nullable(String),
    wake_category     Nullable(Enum8('L'=1,'M'=2,'H'=3,'J'=4)),
    is_complete_arrival UInt8,                     -- ASMA entry AND touchdown both present
    method_version    LowCardinality(String),
    provenance_class  Enum8('inferred'=3),
    processed_at      DateTime64(3, 'UTC')
)
ENGINE = ReplacingMergeTree(processed_at)
PARTITION BY toYYYYMM(first_seen)
ORDER BY (leg_id);
```

### 25.3 Flight event

```sql
CREATE TABLE flight_event
(
    leg_id           UUID,
    event_type       Enum8('liftoff'=1,'touchdown'=2,'asma_entry'=3,
                           'holding_start'=4,'holding_end'=5,'go_around'=6),
    event_time       DateTime64(3, 'UTC'),
    time_uncertainty_s Float32,                    -- from sample spacing
    latitude         Float64,
    longitude        Float64,
    altitude_m       Nullable(Float32),
    airport_icao     Nullable(String),
    runway_ident     Nullable(String),
    detection_method LowCardinality(String),
    method_version   LowCardinality(String),
    confidence       Float32,                      -- [0,1], §36 defines the components
    provenance_class Enum8('inferred'=3),
    processed_at     DateTime64(3, 'UTC')
)
ENGINE = ReplacingMergeTree(processed_at)
PARTITION BY toYYYYMM(event_time)
ORDER BY (leg_id, event_type, event_time);
```

### 25.4 Arrival ASMA record

```sql
CREATE TABLE arrival_asma
(
    leg_id                UUID,
    airport_icao          LowCardinality(String),
    asma_entry_time       DateTime64(3, 'UTC'),
    touchdown_time        DateTime64(3, 'UTC'),
    transit_time_s        Float32,                 -- derived
    entry_sector          UInt8,                   -- 0..7, 45° bearing octants
    entry_bearing_deg     Float32,
    runway_ident          LowCardinality(String),
    wake_category         Enum8('L'=1,'M'=2,'H'=3,'J'=4),
    reference_time_s      Float32,                 -- our unimpeded estimate
    reference_sample_n    UInt32,                  -- how many flights backed it
    reference_grouping    LowCardinality(String),  -- which fallback level was used
    additional_asma_s     Float32,                 -- transit − reference
    had_holding           UInt8,
    confidence            Float32,
    method_version        LowCardinality(String),
    provenance_class      Enum8('inferred'=3),
    processed_at          DateTime64(3, 'UTC')
)
ENGINE = ReplacingMergeTree(processed_at)
PARTITION BY toYYYYMM(touchdown_time)
ORDER BY (airport_icao, touchdown_time, leg_id);
```

### 25.5 Airport interval (15 min) — the operator's unit of work

```sql
CREATE TABLE airport_interval_15m
(
    airport_icao          LowCardinality(String),
    interval_start        DateTime('UTC'),
    arrivals_landed       UInt16,
    departures_observed   UInt16,
    inbound_within_40nm   UInt16,
    inbound_within_100nm  UInt16,
    inbound_within_200nm  UInt16,
    aircraft_holding      UInt16,
    mean_additional_asma_s Nullable(Float32),
    p90_additional_asma_s  Nullable(Float32),
    n_asma_samples        UInt16,
    -- weather context, joined from nearest valid METAR
    wind_dir_deg          Nullable(UInt16),
    wind_speed_kt         Nullable(UInt8),
    visibility_m          Nullable(UInt32),
    ceiling_ft            Nullable(UInt32),
    wx_significant        Nullable(String),
    metar_age_s           Nullable(UInt32),        -- staleness is explicit
    -- data quality, always visible
    observation_gap_s     UInt32,
    coverage_ratio        Float32,
    provenance_class      Enum8('derived'=2),
    method_version        LowCardinality(String),
    processed_at          DateTime64(3, 'UTC')
)
ENGINE = ReplacingMergeTree(processed_at)
PARTITION BY toYYYYMM(interval_start)
ORDER BY (airport_icao, interval_start);
```

### 25.6 Operational event and evidence

```sql
CREATE TABLE operational_event
(
    event_id          UUID,
    airport_icao      LowCardinality(String),
    event_type        Enum8('arrival_capacity_degradation'=1,
                            'throughput_collapse'=2,
                            'holding_surge'=3),
    detected_at       DateTime64(3, 'UTC'),
    onset_interval    DateTime('UTC'),
    resolved_at       Nullable(DateTime64(3, 'UTC')),
    severity          Enum8('watch'=1,'elevated'=2,'severe'=3),
    peak_additional_asma_s Float32,
    n_affected_arrivals    UInt16,
    detector_version  LowCardinality(String),
    provenance_class  Enum8('inferred'=3)
)
ENGINE = ReplacingMergeTree(detected_at)
PARTITION BY toYYYYMM(detected_at)
ORDER BY (event_id);

CREATE TABLE event_evidence
(
    event_id       UUID,
    signal_name    LowCardinality(String),   -- e.g. 'additional_asma_z'
    signal_value   Float32,
    baseline_value Float32,
    z_score        Float32,
    contribution   Float32,                  -- share of the trigger
    observed_at    DateTime('UTC')
)
ENGINE = MergeTree
ORDER BY (event_id, signal_name, observed_at);
```

Evidence is a **first-class table**, not a log line. An alert a user cannot interrogate is an alert they will
learn to ignore.

---

## 26. Data Contracts

### 26.1 Contract structure

Each source has a versioned contract in `contracts/` declaring: schema (field, type, nullability, unit,
range), semantic guarantees, freshness expectation, volume expectation, owner, and breaking-change policy.

Example — `contracts/opensky_states_v1.yaml`:

```yaml
source: opensky
endpoint: /api/states/all
version: 1
owner: airops-collector
schema:
  icao24:        {type: string, pattern: "^[0-9a-f]{6}$", nullable: false}
  time_position: {type: integer, unit: unix_seconds, nullable: true}
  longitude:     {type: number, min: -180, max: 180, nullable: true}
  latitude:      {type: number, min: -90,  max: 90,  nullable: true}
  baro_altitude: {type: number, unit: metres, min: -500, max: 16000, nullable: true}
  velocity:      {type: number, unit: m_per_s, min: 0, max: 350, nullable: true}
  vertical_rate: {type: number, unit: m_per_s, min: -50, max: 50, nullable: true}
  on_ground:     {type: boolean, nullable: false}
semantics:
  time_position: "validity time of the position; MAY lag last_contact"
  baro_altitude: "pressure altitude at 1013.25 hPa, NOT height above aerodrome"
  callsign:      "ATC callsign, space-padded, MAY change mid-flight, NOT unique"
freshness:
  max_age_seconds: 120
volume:
  expected_rows_per_poll: {min: 50, max: 2000}
on_breach:
  unknown_field:   log_and_pass      # additive change must not stop acquisition
  missing_field:   quarantine_record
  range_violation: quarantine_record
  volume_anomaly:  alert_only        # never stop acquisition on a volume anomaly
```

### 26.2 The overriding contract rule

> **A contract breach must never stop acquisition.** Records that fail validation are written to the raw zone
> unchanged and quarantined *downstream*.

Because raw is unbackfillable (F4), a strict schema check at the edge could destroy a day of data over an
additive upstream change. Validation belongs after durability, always.

### 26.3 Reference data versioning

Reference snapshots are content-hashed and pinned: `ref_runway_2026-09-01_a3f9c2`. Derived records store the
reference version used. A runway threshold correction therefore does not silently rewrite history — it
produces a new `method_version` and a documented recomputation (§50.4).

---

## 27. Data Quality

### 27.1 Domain-aware checks

| Check | Rule | On failure |
|---|---|---|
| Coordinate validity | lat ∈ [−90,90], lon ∈ [−180,180], not (0,0) | quarantine |
| Altitude plausibility | baro ∈ [−500, 16 000] m | quarantine |
| Velocity plausibility | ≤ 350 m/s (≈680 kt) | quarantine |
| Vertical rate | \|vr\| ≤ 50 m/s | quarantine |
| Impossible jump | implied speed between consecutive samples > 400 m/s | drop later sample, flag leg |
| Timestamp monotonicity | within a leg, `time_position` strictly increasing after dedup | reorder; alert if > 0.1 % |
| Duplicate rate | duplicates ÷ total per hour | alert > 5 % |
| Source freshness | newest `time_position` vs now | alert > 120 s |
| Volume | rows/hour vs 8-week same-hour baseline | alert outside ±50 % |
| Ground-flag coherence | `on_ground=1` with baro > 500 m above field | flag, do not trust for touchdown |
| Airport identifier | ICAO exists in the pinned reference snapshot | quarantine |
| Weather sanity | visibility ∈ [0, 10 000] m; wind ≤ 200 kt; dewpoint ≤ temp | quarantine |
| Trajectory continuity | `coverage_ratio` = observed ÷ expected samples | legs < 0.7 excluded from ASMA, counted separately |
| Orphan reference | event referencing an unknown runway | quarantine |
| Null growth | null rate per field vs trailing 7 days | alert on doubling |

### 27.2 External validation — three tiers

This section is the credibility of the project. The tiers are ordered by strength, and **each states what it
cannot prove**.

**v2.0 change:** all tiers now run against the **historical corpus** (25 overlapping Mondays, F23) rather than
against months of self-collected data. Tier B has been **split** into B1 (day-matched, strong) and B2
(month-sampled, preliminary), because the Monday-only archive (F25) makes the old single Tier B
methodologically weaker than v1.0 assumed — and saying so is better than quietly reporting it anyway.

#### Tier A — Event-level (strongest): OPDI comparison **[7-DAY V1]**

| | |
|---|---|
| **Compares** | Our `flight_event` vs OPDI T08 lift-off, T14 40 NM crossing, T17 touchdown |
| **Corpus** | The overlap Mondays (F23) — raw input and ground truth exist for the *same* flights |
| **Matching** | Same `icao24`, same event type, same UTC day, **\|Δt\| ≤ 300 s**; nearest in time when multiple candidates; each OPDI event matched at most once |
| **Sample target — corpus-aware** | **≥ 1 000 matched touchdown events across ≥ 3 airports**, *or* **≥ 80 % of the eligible OPDI population** where the corpus cannot supply 1 000. **The eligible population is measured on Day 1 by `airops opdi-census`, before any results are seen** — the target is set from the corpus, not assumed |
| **Population reporting — mandatory** | **eligible / detected / matched / unmatched (with reasons)** must be published whatever the numbers say. A match rate without its denominator is not a result |
| **Reported** | signed Δt median and p95; fraction within ±30 s and ±60 s; unmatched-case analysis by cause |
| **Pre-registered acceptance — never changed after seeing results** | touchdown median \|Δt\| **≤ 30 s**, p95 **≤ 120 s**; 40 NM crossing median \|Δt\| **≤ 45 s** |
| **The discipline** | The **sample target adapts** to what the corpus contains. The **timing thresholds do not.** If touchdown misses, iterate the algorithm or publish the achieved figure with the claim lowered — **never move the threshold** |
| **Cadence sensitivity (new)** | The archive is 10 s; live polling is 25 s. Downsample the corpus to 25 s and 60 s and re-run detection, tabulating accuracy loss. **This converts §21.1's cadence argument from reasoning into evidence** |
| **What it cannot prove** | **Absolute accuracy.** OPDI is itself derived from OpenSky ADS-B by an independent algorithm. Common-mode errors — receiver gaps, `on_ground` noise, coverage holes — affect both. **Agreement is an upper bound on accuracy, never a proof of it.** Every published claim must say "agreement", never "accuracy" |

#### Tier B1 — Day-matched count validation (strong, **new in v2.0**) **[7-DAY V1]**

| | |
|---|---|
| **Compares** | Our detected arrivals per airport per day vs **EUROCONTROL published daily airport traffic for the exact same dates** (F9) |
| **Why it is strong** | Both sides are **daily, day-matched, same airports, same dates** — no sampling mismatch, no methodology gap. It directly measures ADS-B coverage completeness |
| **Reported** | Per airport-day: our count, their count, ratio, absolute difference. Aggregate: median detection ratio and its spread |
| **Pre-registered acceptance** | median detection ratio ∈ **[0.85, 1.05]** per airport, with the distribution reported |
| **Value** | Converts `coverage_ratio` from a **self-reported** number into an **externally validated** one — arguably the single most useful validation in the project after Tier A |
| **What it cannot prove** | Event *timing* correctness (that is Tier A) or metric correctness (Tier B2). A ratio near 1.0 with badly wrong touchdown times is entirely possible |

#### Tier B2 — Metric-level (**preliminary** in v2.0): EUROCONTROL published ASMA **[7-DAY V1, preliminary]**

| | |
|---|---|
| **Compares** | Our additional ASMA time per arrival vs EUROCONTROL's published **monthly** figure |
| **Why preliminary** | Our corpus is **Mondays only** (F25). We compare a ~4-Monday sample against their all-days month. This is a **sampling comparison, not like-for-like**, and no amount of statistics fixes that |
| **Reported** | Spearman ρ and mean signed bias across airport-months, **with n and bootstrap CIs**, explicitly labelled **PRELIMINARY** |
| **Bias probe** | Tier B1 reveals whether our Mondays run above or below the monthly mean in traffic, giving the **direction** of the sampling bias — so the bias is characterised rather than merely acknowledged |
| **Acceptance** | **None pre-registered.** Reported as an observation, not a pass/fail. Promoting it to a validated result requires a full-month corpus, which the archive cannot supply |
| **Additional known biases** | EUROCONTROL uses APDF actual landing and stand data over *all* flights; our runway assignment is inferred; our reference-time estimator is our own (§33.2); our entry sectors are 45° octants, theirs airport-specific |
| **Honesty rule** | If a defensible figure cannot be produced, **report the harness and the sample and state that it is insufficient.** Do not manufacture a number |

#### Tier C — Proxy / correlation only (weak) **[7-DAY V1, exploratory]**

| | |
|---|---|
| **Compares** | Our daily degradation score per airport-day vs published daily arrival ATFM delay per arrival |
| **Corpus** | Up to 25 Mondays × 4 airports = **100 airport-days** — thin but not trivial |
| **Reported** | **Spearman ρ over airport-days**, with n. Labelled **exploratory** |
| **Explicitly forbidden claims** | ❌ event-level precision/recall · ❌ **warning lead time** · ❌ "detected N minutes before" · ❌ any sub-daily timing claim |
| **Why** | The labels are **daily aggregates**. Daily labels cannot validate sub-daily detection timing — the ground truth's temporal resolution is coarser than the claim. Asserting lead time would be unfalsifiable |
| **Construct mismatch** | ATFM delay is **regulation-attributed**. An airport can queue without a regulation and hold a regulation without queueing (§9.4). Correlated, not identical |
| **Upgrade path** | EUROCONTROL NM B2B access (F18) or a published regulation archive with start/end timestamps would promote Tier C to event level and make lead time measurable. Recorded as OQ-3 (§68) |

### 27.3 The honesty rule

Every validation figure published anywhere carries its tier, its sample size, and its "cannot prove" clause.
A CI check (§47) fails the build if the README contains the words *accuracy*, *precision*, *recall* or *lead
time* in a Tier B or C context.

### 27.4 Gaps are data

Acquisition gaps are stored in a `data_gap` table with `(source, start, end, cause)`, rendered on every chart,
and excluded from — never interpolated into — metric denominators. An interval whose `coverage_ratio` < 0.7 is
published as *insufficient data*, not as a low value.

---

## 28. Flight Identity Strategy

### 28.1 The problem

None of `icao24`, `callsign`, flight number or registration is a flight identifier:

| Identifier | Identifies | Fails because |
|---|---|---|
| `icao24` | an **airframe** | one airframe flies many legs per day; reassignable on sale; occasionally spoofed or anonymised |
| `callsign` | an **ATC callsign** | space-padded, may change mid-flight, reused across days, not unique at an instant |
| flight number | a **commercial service** | not broadcast; requires a schedule we do not have |
| registration | an **airframe** | not broadcast; only via the aircraft database |

### 28.2 Decision

**A flight leg is a synthesised entity.** `leg_id = UUIDv5(namespace, icao24 || first_seen_epoch_ms)` — stable
across reprocessing because both inputs come from immutable raw.

Sessionisation rule — a new leg starts when **any** holds:

1. observation gap > **900 s**, or
2. an `on_ground` false→true→false cycle with ≥ **300 s** continuously on ground, or
3. an `icao24` reappears > **40 NM** from its last position with an implied speed > 400 m/s (teleport ⇒
   different session, not a valid movement).

`callsign` is attached as **`callsign_mode`** (most frequent within the leg) plus `callsign_variants`, and is
**never** used as a join key.

### 28.3 Consequences accepted

- Two consecutive short legs with a fast turnaround (< 5 min on ground) may merge. Measured in Phase 3; if the
  rate exceeds 2 %, thresholds are tuned against OPDI flight lists.
- Anonymised/spoofed `icao24` produces phantom legs. Detected via implausible kinematics and excluded from
  metrics, counted in a `identity_anomaly` metric.
- The 900 s / 300 s / 40 NM constants are **tunable parameters validated against OPDI flight lists**, not
  magic numbers. Their sensitivity is reported (§53.3).

---

## 29. Trajectory Reconstruction

### 29.1 Pipeline

```mermaid
flowchart TD
    A["Raw state vectors<br/>for one icao24, one day"] --> B["Drop null position"]
    B --> C["Dedup on icao24 + time_position<br/>keep latest poll_received_at"]
    C --> D["Sort by time_position"]
    D --> E["Plausibility filter<br/>alt, velocity, vertical rate"]
    E --> F["Impossible-jump rejection<br/>implied speed > 400 m/s"]
    F --> G["Sessionise into legs<br/>gap 900s / ground 300s / teleport 40NM"]
    G --> H["Median filter altitude, window 3"]
    H --> I["Annotate gaps<br/>max_gap_s, coverage_ratio"]
    I --> J["Compute derived kinematics<br/>distance, bearing, closure rate"]
    J --> K["Event inference — §30"]
    K --> L["Confidence scoring — §36"]
```

### 29.2 Why smoothing is minimal

Only a 3-sample median filter on altitude, and only for event detection — never written back as the observed
value. Heavier smoothing (Kalman) would improve visual trajectories while **biasing the event times that are
the actual product**. Aggressive smoothing is a trap: it makes charts prettier and metrics worse.

### 29.3 Gap handling

Gaps are annotated, never filled. A leg carries `max_gap_s` and `coverage_ratio`. Legs with a gap straddling
a detection window are excluded from that event type and counted, so exclusions are visible rather than
silent.

---

## 30. Flight Lifecycle Inference

### 30.1 State machine

```mermaid
stateDiagram-v2
    [*] --> Unknown
    Unknown --> OnGround: on_ground stable, low speed
    Unknown --> Airborne: airborne, altitude known
    OnGround --> Taxi: groundspeed > 5 kt
    Taxi --> Liftoff: ground to airborne + climb
    Liftoff --> Climb
    Climb --> Cruise: vertical rate near zero, above FL200
    Cruise --> Descent: sustained negative vertical rate
    Descent --> Holding: holding criteria met
    Holding --> Descent: holding ends
    Descent --> Approach: inside 40 NM, descending
    Approach --> Touchdown: altitude to field elevation + ground
    Approach --> GoAround: climb from below 1000 ft AAL near runway
    GoAround --> Approach
    Touchdown --> RolloutTaxi
    RolloutTaxi --> OnGround
    OnGround --> [*]
```

V1 detects and publishes **lift-off, ASMA entry, holding, touchdown**. Phases (climb/cruise/descent) are
annotations only. Go-around is detected but **published as experimental** (§30.5).

### 30.2 Altitude reference — a correctness detail that matters

`baro_altitude` is pressure altitude at 1013.25 hPa. Height above aerodrome level requires the local QNH:

```
h_AAL ≈ baro_altitude_m + (QNH_hPa − 1013.25) × 8.23 m/hPa − field_elevation_m
```

At QNH 980 hPa the correction is ≈ **−273 m (−896 ft)** — far larger than any detection threshold. Ignoring it
would systematically bias touchdown detection on low-pressure days, which are exactly the disrupted days the
product exists to analyse. QNH comes from the airport's METAR; when unavailable, `geo_altitude` is used with a
lower confidence and the record is flagged.

### 30.3 Touchdown detection

Because `on_ground` is unreliable near the runway (§9.1), detection uses three signals and requires two:

1. **Ground-flag transition** — first `on_ground=1` preceded within 120 s by `on_ground=0`.
2. **Altitude crossing** — linear interpolation of `h_AAL` crossing 0 with a descent rate in [−1, −8] m/s.
3. **Geometry** — position within **1.5 NM** of a runway centreline and within the runway's longitudinal extent.

```
touchdown_time = interpolate(h_AAL → 0) between the last airborne
                 and first ground sample, constrained to the runway box
time_uncertainty_s = (t_next − t_prev) / 2       -- half the sample gap
```

At a 25 s cadence, `time_uncertainty_s ≈ 12.5 s`, which sets the floor for Tier A's ±30 s target. **The
accuracy ceiling is the polling cadence** — which is exactly why cadence is defended in §21.1.

### 30.4 Runway assignment

Candidate runways come from the pinned OurAirports snapshot. For each, compute perpendicular distance from
the touchdown point to the threshold-to-threshold segment and the heading difference from the smoothed track.

```
score = w1 · exp(−d_perp / 200 m) + w2 · cos(Δheading)
assign argmax(score)  subject to  d_perp ≤ 1.5 NM  and  |Δheading| ≤ 30°
confidence = margin between best and runner-up, normalised
```

Parallel runways (EHAM has six; EDDL two) are the hard case — 18R/18C are ~1.8 km apart, comfortably
resolvable, but 36L/36R at some airports are not. Where the margin is below threshold, the runway is recorded
as `null` with the candidate set retained, and the arrival falls back to a runway-agnostic reference-time
group (§33.2). **Guessing is worse than abstaining**, because a wrong runway corrupts the reference-time
model for two groups at once.

### 30.5 Holding detection

```
Sliding window W = 240 s over the descent/approach phase.
Holding when ALL hold:
  1. Σ|Δtrack| over W  ≥ 270°            (a turn of at least three-quarters of a circle)
  2. net closure toward destination < 2 NM
  3. altitude band within ±300 ft
  4. distance to destination ∈ [5, 100] NM
Consecutive qualifying windows merge into one holding interval.
```

Rationale: a standard holding pattern is a 4-minute racetrack (two 180° turns), so a 240 s window with ≥270 °
of cumulative turn and no net progress captures it while rejecting ordinary vectoring turns, which do make
progress. At 25 s sampling there are ~10 samples per window — adequate. At 60 s (night) there are 4, so
**holding detection is disabled overnight** and the interval is marked `insufficient_sampling`.

Validated against OPDI holding events as a **cross-check only** (A5), not as Tier A, until OPDI's own method
is confirmed comparable.

### 30.6 Go-around — experimental

Detected as a climb from below 1 000 ft AAL within 3 NM of a runway threshold, followed by re-approach. Rare
(~1 in 500 arrivals), so a real sample takes months. Published as **experimental**, excluded from all metrics
and from validation acceptance, and reported as a raw count only.

---

## 31. Geospatial Strategy

### 31.1 What is genuinely needed

| Need | Method | Why not something heavier |
|---|---|---|
| Distance to airport | Haversine / `greatCircleDistance` | 4 airports × 900 aircraft = 3 600 comparisons per poll — microseconds |
| 40 NM ring crossing | Sign change of (distance − 74 080 m), time-interpolated | A geofence polygon adds nothing over a circle |
| Entry sector | Bearing at crossing, binned to 45° octants | Airport-specific sectors would need EUROCONTROL's definitions (unavailable) — documented deviation |
| Runway assignment | Point-to-segment perpendicular distance + heading | §30.4 |
| Surface reasoning | `pointInPolygon` against OSM polygons in ClickHouse dictionaries | PostGIS would be a second database for one function |
| Airspace density | `geoToH3` at resolution 6 (~36 km² cells) | The one place a spatial index earns its place |

### 31.2 Conventions

WGS84 throughout, `(longitude, latitude)` order in all geometry APIs and `(latitude, longitude)` in
human-facing display — a distinction that causes real bugs, so it is enforced by named types in code and
asserted in unit tests. Distances in metres internally, nautical miles at the presentation edge. **40 NM =
74 080 m exactly.**

### 31.3 The great-circle question

Over a 40 NM radius the difference between great-circle and rhumb-line distance is under 0.1 %, and the
Haversine spherical-Earth approximation errs by ≤ 0.5 % versus the WGS84 ellipsoid — about 370 m at 40 NM.
That is below our position uncertainty, so **Haversine is used and the error is documented** rather than
adopting geodesic solutions that cost more and change nothing.

### 31.4 Why no PostGIS

Every operation above is available in ClickHouse (F20) or is a 20-line function. Polygon preprocessing —
simplification, validity repair — happens **offline in Python with Shapely/GeoPandas** and is loaded as a
versioned dictionary. Adding PostGIS would mean a second database to run, back up, secure and pay for, to
serve `pointInPolygon`. Rejected as ADR-013.

---

## 32. Operational Metrics

| Metric | Definition | Class | Interval |
|---|---|---|---|
| **Arrivals landed** | count of touchdown events | inferred | 15 min |
| **Arrival throughput** | arrivals landed × 4 | derived | hourly rate |
| **Inbound demand 40/100/200 NM** | distinct legs inside the ring with closure > 0 | derived | instant |
| **Aircraft holding** | legs with an active holding interval | inferred | instant |
| **Mean / p90 additional ASMA** | §33 | inferred | 15 min |
| **ASMA transit time** | ASMA entry → touchdown | derived | per arrival |
| **Runway utilisation share** | arrivals per runway ÷ total | inferred | hourly |
| **Coverage ratio** | observed ÷ expected samples | derived | 15 min |
| **Weather context** | wind, visibility, ceiling, significant wx, METAR age | observed | per METAR |

Every metric is published with its `n_samples` and `coverage_ratio`. A mean over three arrivals is not
presented the same way as a mean over forty.

---

## 33. Airport Pressure / Disruption Logic

### 33.1 What was rejected

An "Airport Pressure Index" as a weighted sum of hand-picked signals with hand-picked weights is **rejected**.
It cannot be validated, its weights cannot be defended, and it is the single most common way portfolio
projects lose credibility. There is no ground truth for an invented number.

### 33.2 What replaces it — additional ASMA time

We reimplement a **published metric with a published definition** (F10). The only piece we must estimate is
the unimpeded reference time.

**Reference-time estimator. [REVISED v2.0 — cold start eliminated]**

v1.0 used a *trailing 90-day window over live-collected data*, which meant the core metric could not be
computed until the collector had run for 90 days. That was the second-worst dependency in the old plan.

v2.0 replaces it with a **versioned calibration corpus built from the historical archive** (F21–F23),
computed once and referenced by version:

```
CALIBRATION (offline, once, from the historical corpus — not from live data):

Primary grouping  g = (airport, entry_sector)          <- 4 airports x 8 octants = 32 groups
Optional refine   g = (airport, entry_sector, runway)  <- used ONLY where n >= 30
Fallback          g = (airport)                        <- low confidence, flagged

  sample  S_g = ASMA transit times across the historical corpus,
                excluding arrivals with detected holding
  require |S_g| >= 30
  reference_time(g) = 20th percentile of S_g

OUTPUT: reference_corpus artefact, content-hashed and versioned.
        Every arrival_asma row records reference_corpus_version,
        reference_grouping (which level was used) and reference_sample_n.
```

**Simplified for V1 [REVISED].** v1.0 specified a four-dimensional grouping with a five-level fallback ladder.
That is the right *eventual* design, but it is over-engineered for this corpus and this budget:

- 4 airports × 8 sectors = **32 primary groups**. EHAM alone contributes roughly 150 arrivals per sector per
  Monday, so the primary grouping is comfortably populated from a single corpus day.
- **Wake-category stratification moves post-V1.** It adds a dimension that splits every group by 3–4, pushing
  many below n = 30 and forcing constant fallback — added complexity buying *less* statistical power at this
  sample size, not more.
- Two levels (optionally three) instead of five means `reference_grouping` is interpretable at a glance rather
  than requiring a lookup table to read.

`reference_corpus_version`, `reference_grouping` and `reference_sample_n` are **all retained** — the
auditability was never the expensive part.

**Why this is better, not merely faster:**

| Property | v1.0 trailing window | v2.0 calibration corpus |
|---|---|---|
| Time to first metric | 90 days | Immediate |
| Reproducibility | Reference drifts daily; a metric is not reproducible after the fact | **Frozen and versioned** — a number can be recomputed exactly, forever |
| Auditability | "Which reference produced this?" is unanswerable | `reference_corpus_version` answers it |
| Live and historical consistency | Different references for the same airport | **Identical reference on both paths** |

**Justification of each choice** (these are ours, and Tier B2 probes them):

- **20th percentile, not the minimum.** The minimum is a single outlier — one aircraft with a favourable
  tailwind and a straight-in. The 20th percentile is robust and approximates "a good but not exceptional
  transit". EUROCONTROL describes a statistical approximation from a reference sample without publishing the
  exact rule, so this is our documented estimator.
- **Holding excluded**, since holding is by definition impeded.
- **n ≥ 30** so a percentile is meaningful.
- **45° octant sectors** are a documented deviation from EUROCONTROL's airport-specific sectors, which are
  unavailable to us.

**The Mondays-only caveat, stated plainly (F25).** The corpus contains only Mondays. The reference time is a
*fast-tail transit* — closer to a physical property of the approach geometry than to a schedule artefact — so
day-of-week sensitivity should be low. **That is an argument, not a proof.** It is recorded as a known
limitation, tested by the reference-percentile sensitivity sweep (§53.3), and it is one reason Tier B2 is
preliminary rather than pass/fail.

**Corpus staleness.** The corpus is 2022; live data is 2026. Runway configurations, procedures and traffic
levels change. The reference is therefore a **2022-calibrated baseline applied to live data**, which is stated
wherever a live additional-ASMA figure is displayed. Recalibrating against a live corpus is a post-V1 task,
and the versioning scheme already supports it.

### 33.3 Degradation detection

Baselines are per `(airport, weekday_bin, hour)` over a trailing 8 weeks, expressed as robust z-scores using
median and MAD (not mean/σ — the distributions are right-skewed and outlier-heavy).

```
z(x) = 0.6745 · (x − median) / MAD

Trigger a candidate when, for ≥ 3 consecutive 15-min intervals:
    z(mean_additional_asma) ≥ 2.0
AND ( z(arrivals_landed) ≤ −1.0  OR  z(aircraft_holding) ≥ 2.0 )
AND coverage_ratio ≥ 0.7                       -- never alert on thin data

Severity:  watch    z ∈ [2.0, 3.0)
           elevated z ∈ [3.0, 4.0)
           severe    z ≥ 4.0

Resolve when z < 1.5 for 3 consecutive intervals.
```

**Evidence assembly** is the point of the design: rather than firing separate alerts for "throughput down",
"holding up" and "visibility falling", the detector emits **one** `operational_event` with an `event_evidence`
row per contributing signal, each with its value, baseline, z-score and contribution share. This is the
difference between an alerting system an operator uses and one they mute.

### 33.4 Honest statement of what this is

This is a **statistical anomaly detector over a reimplemented published metric**, validated at daily
granularity by correlation only (Tier C). It is not a validated disruption predictor, and the document never
calls it one.

---

## 34. ML Problem Definition

### 34.1 ML is deliberately excluded from V1 **[REVISED v2.0]**

| Reason | Detail |
|---|---|
| **Time** | Chronological splitting, walk-forward validation, leakage analysis, calibration and per-segment evaluation is **≥ 40 h done properly** — over half the entire seven-day budget |
| **Sequencing** | Features come from the reconstruction pipeline. Training on unvalidated features means a model built on unknown-quality inputs, then retraining once Tier A passes. Wasted work, twice |
| **Corpus shape** | The historical corpus is **Mondays only** (F25) — 25 non-consecutive days. **Walk-forward validation over non-consecutive weekly snapshots is not a defensible temporal evaluation**, and pretending otherwise would be exactly the kind of overclaiming this document exists to prevent |
| **Honesty** | A model that beats no baseline is not a result. Doing this badly is worse than not doing it |

Note that the corpus argument is *stronger* than v1.0's cold-start argument, not weaker. The historical
archive solved the data-volume problem but **not** the temporal-continuity problem, and time-series ML needs
continuity. Recognising that distinction is the reason ML stays out.

**What V1 does instead:** ship the deterministic estimator plus the statistical detector, and design the
feature table now so post-V1 ML is an addition, not a rewrite. **Post-V1, the live collector supplies the
consecutive-day history that makes proper temporal evaluation possible** — which is the honest sequencing.

### 34.2 The post-V1 problem, specified now

**Target.** Mean additional ASMA time per arrival, per airport, per 15-min interval, at horizons **+30, +60,
+90 min**.

**Why this target:** the label is computed by our own validated pipeline; it is the quantity the primary user
acts on; it is continuous and evaluable; and it has honest, strong baselines that are hard to beat.

**Framing:** regression with quantile loss at τ ∈ {0.1, 0.5, 0.9}, so the output is a prediction interval.
An operator needs "likely 8–19 minutes", not a false-precision point estimate.

**Baselines that must be beaten** (a model that fails is reported as failing):

1. **Persistence** — the current value.
2. **Seasonal naive** — same airport, weekday, time-of-day, trailing 8 weeks.
3. **Rolling mean** — last 4 intervals.
4. **Linear regression** on demand + weather.

### 34.3 Secondary problem, later still

Per-flight ETA to touchdown. Deferred because the baseline (remaining distance ÷ groundspeed) is genuinely
strong, and beating it requires modelling sequencing effects — a harder problem best attempted after the
airport-level model works.

---

## 35. Feature Engineering

Designed now so the schema is stable; populated in V1 as an ordinary metrics table.

| Group | Features | Availability cutoff |
|---|---|---|
| Demand | inbound within 40/100/200 NM; arrivals scheduled-equivalent from inbound counts; demand slope over 30 min | t |
| State | current mean/p90 additional ASMA; arrivals landed last 4 intervals; holding count | t |
| Weather observed | wind speed/direction, crosswind and headwind components vs active runway, visibility, ceiling, significant wx, QNH | t |
| Weather forecast | TAF-derived visibility/ceiling/wind at t+30/60/90 | t (TAF issue time ≤ t) |
| Temporal | hour, weekday, day-of-year sin/cos, holiday flag | t |
| Configuration | active arrival runway set, runway change in last hour | t |
| Baseline | seasonal median and MAD for this (airport, weekday, hour) | t, from data ≤ t − 1 day |
| Quality | coverage ratio, METAR age, n_asma_samples | t |

### 35.1 Leakage controls

- **Point-in-time correctness.** Every feature is computed only from data whose `poll_received_at ≤ t`.
  Feature generation reads a view that filters on ingestion time, not event time — because a state vector with
  `time_position` at t may arrive after t.
- **Label horizon separation.** The label at t+h uses arrivals that touched down in [t+h, t+h+15min]; a flight
  contributing to the label must not contribute to features at t.
- **Baseline features exclude the current day**, or the model would see its own label distribution.
- **Reference times used in features are frozen at t**, since the 90-day reference window would otherwise
  include future arrivals.
- Train and serve share **one implementation** of feature computation. Any divergence is a bug class caught by
  a train/serve consistency test (§52.6).

---

## 36. Confidence Scoring

Not ML — a deterministic, documented function, because the alternative is an unexplained number.

```
confidence(event) = w_s · sampling + w_g · geometry + w_c · corroboration
                    (weights sum to 1, currently 0.4 / 0.4 / 0.2)

sampling      = clip(1 − time_uncertainty_s / 60, 0, 1)
geometry      = clip(1 − d_perp / 2778 m, 0, 1)          -- 1.5 NM
corroboration = fraction of the 3 touchdown signals (§30.3) that agree
```

Confidence is **reported, not thresholded away**. Low-confidence events are stored and shown greyed rather
than dropped, because dropping them silently biases metrics toward well-covered aircraft. Metrics exclude
events below 0.5 and **report how many were excluded**.

---

## 37. ML Training Strategy (post-V1)

| Aspect | Decision |
|---|---|
| Model | LightGBM with quantile objective; compared against the four baselines |
| Splitting | **Chronological only.** Train ≤ T₁, validate (T₁, T₂], test > T₂. A random split would leak future weather into past predictions |
| Validation | Walk-forward with expanding window, ≥ 5 folds, each ≥ 14 test days |
| Retraining | Weekly, automated, gated on beating the incumbent on the held-out fold |
| Tracking | MLflow — runs, params, metrics, artefacts; backing store SQLite + Blob artefacts, so no extra database |
| Registry | MLflow Model Registry with staging → production promotion |
| Reproducibility | Seed pinned; feature code versioned; training data referenced by partition list + content hash |

---

## 38. ML Evaluation (post-V1)

| Dimension | Requirement |
|---|---|
| Metrics | MAE, RMSE, median AE, pinball loss at τ ∈ {0.1, 0.5, 0.9} |
| Interval calibration | Empirical coverage of the 80 % interval must be 80 % ± 5 pp |
| Per airport | Reported separately — a model good at EHAM and useless at EDDK is not a good model |
| Per horizon | +30 / +60 / +90 separately; skill decays with horizon and must be shown decaying |
| Per weather regime | Segmented by visibility and ceiling bands. **Performance in degraded conditions is the whole point**; aggregate metrics hide it because most intervals are benign |
| Per time | Rolling test-set performance to expose drift |
| vs baselines | Skill score `1 − MAE_model / MAE_baseline` against **all four**. A model that fails to beat seasonal naive is reported as failing |

---

## 39. ML Serving and Monitoring (post-V1)

**Serving:** batch inference every 5 min inside the existing Dagster tick, writing to a `prediction` table.
No model server, no REST inference endpoint, no feature store — at four airports and three horizons that is
12 predictions per tick. **Adding KServe, BentoML, Seldon or Feast here would be architecture theatre.**

**Monitoring:** feature drift (PSI vs the training window, alert > 0.2), prediction drift, realised error as
labels mature, interval coverage, and staleness of the deployed model version.

---

## 40. API Design

FastAPI, read-only, JSON, OpenAPI-generated. Read-only because every write path is the pipeline; an API that
cannot mutate state cannot corrupt it.

| Endpoint | Purpose | p95 target |
|---|---|---|
| `GET /v1/airports` | Reference list with current status | 200 ms |
| `GET /v1/airports/{icao}/state` | Current interval: demand, throughput, ASMA, weather, coverage | **500 ms** |
| `GET /v1/airports/{icao}/intervals?from&to&granularity` | Interval time series | 800 ms |
| `GET /v1/airports/{icao}/arrivals?from&to` | Per-arrival ASMA records | 800 ms |
| `GET /v1/flights/{leg_id}` | Leg detail: events, phase, confidence | 500 ms |
| `GET /v1/flights/{leg_id}/trajectory` | Positions, optionally simplified | **1 500 ms** |
| `GET /v1/events?airport&from&to` | Operational events | 500 ms |
| `GET /v1/events/{event_id}/evidence` | Contributing signals | 300 ms |
| `GET /v1/validation/summary` | Current Tier A/B/C results | 300 ms |
| `GET /v1/health`, `GET /v1/metrics` | Liveness; Prometheus exposition | 50 ms |

**Cross-cutting:** every response carries `provenance_class`, `method_version`, `computed_at` and, where
relevant, `coverage_ratio` and `n_samples`. Cursor pagination on time. `Cache-Control: max-age=60` on interval
endpoints. Errors are RFC 7807 problem documents. **A response never omits its own quality metadata** — that
is how a number gets quoted out of context.

---

## 41. User Interface Scope **[REVISED — three screens]**

**Three** screens, reduced from five. The separate network-overview and incident screens are **removed**:
multi-airport selection lives inside the Airport screen, and degradation evidence lives inside it too.
**Correctness before polish** — no visual work begins until Tier A passes.

| Screen | Content | Answers |
|---|---|---|
| **1. Airport** | **Airport selector across all four**; interval time series (throughput, demand, additional ASMA); weather strip; coverage and gap markers; degradation with its evidence inline; mode banner LIVE / REPLAY | "What is happening here, is it abnormal, and what is the evidence?" |
| **2. Flight** | Trajectory, event timeline with confidence, ASMA transit vs reference | "Why was this aircraft slow?" |
| **3. Validation** | Tier A **populations** (eligible/detected/matched/unmatched) and Δt distributions; cadence sensitivity; Tier B1 detection ratios; Tier B2 marked **preliminary** if present; sample sizes and "cannot prove" notes throughout | "Should I trust this system at all?" |

A separate network screen would show four tiles above a selector that already exists — a screen's worth of
work for a dropdown's worth of information.

Stack: React + a charting library, served statically, calling the API. The Validation screen is a
**V1 requirement**, because a system claiming to reconstruct published metrics must show its own report card.

**Explicitly out of scope:** theming, animation, mobile layouts, authentication UI, landing pages. The UI is
evidence that the data product works, not a design exercise. Screen 4 degrades to a generated Markdown report
if the clock runs out (execution plan §8, cut #8).

---

## 42. Cloud Architecture

### 42.1 Posture

Azure is the platform of record **because of Azure for Students and the €0 constraint** (F15) — not because
its services are uniquely suited. The design principle is:

> **Prefer local and open-source execution. Use ephemeral cloud environments. Teach transferable cloud
> concepts rather than product names.**

Cloud provides exactly two things in V1: **durability** (Blob) and **demonstrable IaC-managed deployment**
(burst environments). It does not provide the inner loop.

### 42.2 Managed vs open-source — every service justified

| Need | Azure managed | OSS / cheaper alternative | Selected | Transferable concept |
|---|---|---|---|---|
| Durable raw zone | Blob / ADLS Gen2 | MinIO on the collector host | **Blob** — off-site durability is the entire point; MinIO on the same host that could fail is not durability | Object storage, lifecycle tiering, immutability, versioning |
| Analytical engine | Azure Data Explorer (paid, always-on) | **ClickHouse OSS** | **ClickHouse** | Columnar/MergeTree, partitioning, MVs, TTL — ADX is the same concepts, rentable later |
| Orchestration | Data Factory | **CLI + `run_ledger`** (V1) · Dagster OSS (post-V1) | **CLI + `run_ledger`** | Idempotency from deterministic identity, not from a scheduler — the more valuable lesson |
| Secrets | Key Vault | SOPS + age in git | **Key Vault** (~$0.01/mo) | Secret scoping, rotation, short-lived credentials |
| Identity | Managed Identity | SAS / service principal | **User-delegation SAS** (collector is off-Azure) | Least privilege, expiry, rotation, and the *limits* of workload identity |
| Observability | Azure Monitor | **Prometheus + Grafana OSS** | **Prometheus/Grafana**; Monitor only for cloud-side resources | SLIs/SLOs, RED method, data-freshness metrics |
| Registry | ACR Basic (~$5/mo) | **GHCR (free)** | **GHCR** | Image supply chain, signing, scanning |
| Compute, burst | AKS Free control plane (F14) + spot node | k3s on the residential host | **AKS in bursts, post-V1** | Managed vs self-hosted K8s, node pools, workload identity |
| IaC | Terraform `azurerm` | Bicep | **Terraform** | Provider-agnostic IaC; **native state locking via blob leases** |

Nothing managed is adopted where an OSS equivalent runs free locally and teaches the same concept.

### 42.3 Environment strategy

| Environment | Lifetime | Contents | Cost |
|---|---|---|---|
| **local** | permanent | Everything via docker-compose; Blob replaced by Azurite or a real dev container | €0 |
| **shared-durable** | permanent | **Blob raw zone + Key Vault only** — the two things that must outlive a laptop | ~$0.30/mo |
| **burst** | hours to days | Full stack on Azure, `terraform apply` → measure → `terraform destroy` | ~$3–8 per burst |

Burst budget: $100 credit ÷ ~$5 ≈ **12–20 demo windows per year**. Ample for evidence collection and for the
post-V1 AKS phase.

---

## 43. Network Architecture

Deliberately minimal, because every network component is a recurring cost and an attack surface.

**shared-durable (permanent):** no VNet at all. Blob is reached over TLS from the residential host using a
scoped SAS. Storage account: `Allow public access = disabled` for blobs, TLS 1.2 minimum, shared-key auth
disabled, firewall restricted to the collector's egress IP where the ISP allows it (with a documented
fallback to SAS-only when the IP is dynamic).

**burst (ephemeral):**

```mermaid
flowchart TB
    subgraph RG["Resource group — ephemeral"]
        subgraph VNET["VNet 10.20.0.0/16"]
            subgraph SNAPP["Subnet app 10.20.1.0/24"]
                APP["Container Apps / AKS node<br/>API + UI + ClickHouse"]
            end
            subgraph SNPE["Subnet private-endpoints 10.20.2.0/24"]
                PE["Private endpoint → Blob"]
            end
        end
        NSG["NSG: inbound 443 only<br/>from the operator IP"]
        PIP["Standard public IP<br/>~$3.65/mo while alive"]
    end
    BLOB[("Blob — permanent,<br/>outside the ephemeral RG")]
    OP["Operator browser"]

    OP -->|HTTPS 443| PIP --> NSG --> APP
    APP --> PE --> BLOB
```

Decisions, each with the money reason stated:

- **No NAT Gateway.** ~$32/mo — more than the entire rest of the design. Egress uses the directly-attached
  public IP, now mandatory since default outbound access is retiring (F17).
- **No Application Gateway / WAF.** ~$20+/mo for a single-operator internal tool.
- **No Front Door / CDN.** One user, one region.
- **Private endpoint to Blob in burst** — costs a little, but teaches private connectivity properly, and it is
  ephemeral.
- **NSG allows 443 only, from the operator's IP.** The burst environment is never open to the internet.

---

## 44. IAM / Security

### 44.1 Threat model

| Asset | Threat | Likelihood | Mitigation |
|---|---|---|---|
| OpenSky client secret | Leak → quota theft, account ban | Medium | Key Vault; never in image or repo; rotated quarterly; gitleaks in CI |
| Blob raw zone | Deletion (the only irreplaceable asset) | Low, catastrophic | Write-only SAS for the collector; **soft delete + versioning + a delete lock**; separate reader identity |
| Azure credential | Leak → credit burn to €0 → **acquisition stops** | Medium | Short-lived SAS; SP with certificate; budget alerts at 25/50/75 % |
| Burst environment | Exposed to the internet | Medium | NSG restricted to the operator IP; destroyed after use; no default-allow rules |
| Collector host | Home network compromise | Low | Non-root container; read-only FS except the spool; no inbound ports; automatic OS updates |
| GA aircraft data | Re-identification of individuals (§11) | Low | Filter to commercial operators; never publish registrations for unmatched aircraft |
| Supply chain | Malicious dependency | Medium | Pinned lockfiles; Dependabot; Trivy on images; SBOM per build |

### 44.2 Principles

- **Least privilege by default.** The collector holds a write-only SAS on one container with a ≤7-day expiry.
  It cannot read, list or delete. Compromising it cannot destroy data.
- **No long-lived secrets** anywhere: not in repo, image, or environment file. CI authenticates to Azure with
  **OIDC federated credentials from GitHub Actions** — no stored client secret.
- **Encryption**: at rest by default (Azure Storage Service Encryption); in transit TLS 1.2+ everywhere,
  including ClickHouse in burst environments.
- **Logging policy**: no credentials, no full URLs with SAS tokens, no aircraft registrations in logs. A CI
  test asserts the log formatter redacts `sig=`, `client_secret` and registration patterns.
- **Auditability**: Blob diagnostic logs retained; Terraform state history is the infrastructure audit trail.

---

## 45. Infrastructure as Code

### 45.1 Structure

```text
infrastructure/
├── modules/
│   ├── raw-storage/          # storage account, container, lifecycle, soft delete, versioning
│   ├── secrets/              # Key Vault, access policies, secret scaffolding
│   ├── burst-compute/        # ephemeral: VNet, NSG, public IP, Container Apps or AKS
│   ├── observability/        # Log Analytics workspace, diagnostic settings
│   └── budget/               # budget + action group + alert rules
└── environments/
    ├── shared-durable/       # permanent: raw-storage + secrets + budget  (apply once)
    └── burst/                # ephemeral: everything else  (apply → measure → destroy)
```

Two environments, not three. dev/staging/prod is the wrong shape when there is one operator and one dataset;
the real boundary is **permanent vs ephemeral**, and the structure says so.

### 45.2 State

- Backend: `azurerm`, in a storage account created once by a bootstrap script (the chicken-and-egg case, and
  the **only** manual step in the entire project — documented as such).
- **Locking is native via blob leases.** No DynamoDB-equivalent needed — a genuine Azure advantage worth
  understanding rather than memorising.
- Separate state files per environment. `burst` state is disposable by design.

### 45.3 Workflow

`fmt` → `validate` → `tflint` → `checkov` → `plan` (posted to the PR) → manual approval → `apply`.
CI authenticates via **OIDC federation**, holding no Azure secret. Every burst apply is followed by a
scheduled destroy check that alerts if a burst environment has lived longer than 48 h — the cost-control
mechanism that makes the €0 constraint real rather than aspirational.

---

## 46. Container / Kubernetes Strategy

### 46.1 The honest assessment

**Kubernetes is not required by this workload, and V1 does not use it.**

| Fact | Implication |
|---|---|
| ~15 rows/s sustained | No horizontal scaling need |
| 5 deployables, ~4 GB RAM total | Fits one small host |
| Collector must be a **singleton** | Replication is a hazard, not a benefit — two pollers would double credit burn and duplicate spool writes |
| Single operator | Every added control plane costs debugging time |

V1 runs **docker-compose locally** and **containers on the residential host**, with health checks, restart
policies and resource limits. That achieves ~80 % of what K8s would give here.

### 46.2 Post-V1 adoption, honestly framed

Kubernetes is adopted in a later phase as **a deliberate skills and deployment-uniformity investment**,
recorded in **ADR-006** with this reasoning stated plainly, not disguised as a scale requirement. A reviewer
who sees "we adopted K8s for operational-model learning, here is what it cost us" will respect it more than an
invented justification they can disprove with arithmetic.

Target: **AKS Free tier control plane ($0, F14) + one B2s spot node**, ephemeral, ~$8 per burst window.

When adopted: namespaces per environment; Deployments for API/UI/orchestrator; **the collector stays off
Kubernetes** (it belongs on the residential host, and a singleton stateful poller is the wrong K8s shape);
readiness/liveness/startup probes; requests and limits; PodDisruptionBudgets; NetworkPolicies default-deny;
workload identity for Blob; Helm for packaging; Argo CD for GitOps.

Explicitly **not** on Kubernetes: the collector (residential, singleton), Blob (managed), and anything whose
failure would stop acquisition.

---

## 47. CI/CD

### 47.1 Pull-request checks

| Check | Tool | Blocking |
|---|---|---|
| Format | `ruff format --check` | ✅ |
| Lint | `ruff` | ✅ |
| Types | `mypy --strict` on `services/` | ✅ |
| Unit tests | `pytest`, coverage ≥ 80 % on algorithm modules | ✅ |
| Contract tests | recorded fixtures vs live schema | ✅ |
| Integration tests | ClickHouse + Azurite in service containers | ✅ |
| Data tests | dbt build against a seeded ClickHouse | ✅ |
| IaC | `terraform validate`, `tflint`, `checkov`, plan on PR | ✅ |
| Secrets | `gitleaks` | ✅ |
| Container scan | `trivy`, fail on HIGH/CRITICAL | ✅ |
| SBOM | `syft` attached to the release | — |
| **Honesty check** | **custom: fails if README contains an unmeasured number, or uses "accuracy"/"precision"/"recall"/"lead time" in a Tier B/C context, or uses "scalable"/"robust"/"enterprise-grade"/"real-time"/"AI-powered" without an adjacent definition** | ✅ |

That last check is unusual and deliberate. The project's core risk is overclaiming; making it a build failure
is the only way that survives contact with deadline pressure.

### 47.2 Deployment

GitHub Actions → GHCR → deploy. Collector: image pulled on the residential host via a pinned tag and a
`docker compose up -d` triggered by a webhook or a scheduled pull. Burst: `terraform apply` from a manually
approved workflow.

**Promotion:** `main` → `local` verification → burst smoke test → residential collector update.
**Rollback:** images are immutable and tagged by commit SHA; rollback is redeploying the previous SHA.
Infrastructure rollback is `git revert` + `apply`. **The collector rolls back first and independently** — it
is the only component whose downtime is unrecoverable.

---

## 48. Observability

### 48.1 System

`airops_poll_attempts_total{outcome}`, `airops_poll_duration_seconds` (histogram),
`airops_oauth_token_refresh_total{outcome}`, `airops_credits_consumed_today`,
`airops_credits_remaining`, `airops_spool_open_segment_bytes`, `airops_spool_sealed_segments`,
`airops_upload_duration_seconds`, `airops_upload_failures_total`, `airops_disk_free_bytes`,
plus RED metrics on the API and `run_ledger` outcomes by command.

### 48.2 Data

`airops_source_freshness_seconds{source}`, `airops_acquisition_gap_seconds_total`,
`airops_observations_ingested_total`, `airops_duplicate_ratio`, `airops_quarantined_records_total{reason}`,
`airops_coverage_ratio{airport}`, `airops_legs_reconstructed_total`,
`airops_events_detected_total{type}`, `airops_low_confidence_ratio{event_type}`,
`airops_reference_group_fallback_level{airport}` — the last one matters because a silent slide from L1 to L5
reference grouping would quietly degrade every ASMA figure.

### 48.3 ML (post-V1)

Inference duration, feature PSI, prediction drift, realised error as labels mature, interval coverage, model
version staleness.

### 48.4 Alerting

Only four things page: acquisition stopped > 5 min; credit exhaustion projected before 23:00 UTC; upload
failures > 15 min; disk > 80 %. Everything else is a dashboard. **Alert fatigue is the failure mode that
kills single-operator systems**, and the alert list is deliberately shorter than the metric list.

Stack: Prometheus + Grafana + OpenTelemetry traces on the API, all self-hosted (free). Azure Monitor covers
cloud-side resources only.

---

## 49. Failure Handling

### 49.1 External dependency resilience

| Control | Setting |
|---|---|
| Connect / read timeout | 5 s / 15 s |
| Retries | 3, exponential backoff, base 2 s, **full jitter** |
| Retry conditions | connection errors, 5xx, 429 |
| 429 handling | honour `X-Rate-Limit-Retry-After-Seconds`; do not retry within it |
| Circuit breaker | open after 5 consecutive failures; half-open probe after 60 s |
| Token refresh | proactive at 25 min (tokens last 30, F1); single-flight to avoid a refresh stampede |
| Credit governor | degrade cadence before exhaustion (§21.1) |

Retries **never** block the spool. A failed poll is recorded as a gap and the next tick proceeds; a stuck
retry loop that misses ten polls is worse than one lost poll.

### 49.2 What the user sees when things break

| Failure | System behaviour | User sees |
|---|---|---|
| **OpenSky unavailable** | Gaps recorded; last-known state retained | Airport tiles greyed with "no data since HH:MM"; charts show gap bands. **No stale value is shown as current** |
| **OpenSky quota exhausted** | Cadence already degraded; if still exhausted, acquisition pauses | Banner: "reduced sampling — data resumes at 00:00 UTC" |
| **Weather delayed** | Last METAR retained with `metar_age_s` | Weather panel shows the age; detections flagged reduced-confidence |
| **Blob unreachable** | Segments accumulate locally (~640 days headroom) | Nothing — acquisition is unaffected. Operator alert only |
| **ClickHouse down** | API 503; pipeline retries | Maintenance page. **Acquisition continues, so no data is lost** |
| **Airport data incomplete** | `coverage_ratio` < 0.7 | Interval shown as "insufficient data", **not as a low value** |
| **Detector uncertain** | Event with low confidence | Shown greyed with confidence, not hidden |

The unifying rule: **absence of data is displayed as absence, never as zero and never as the last value.**

---

## 50. Backfills and Reprocessing

### 50.1 What can and cannot be backfilled

| Data | Backfillable | Mechanism |
|---|---|---|
| **Live OpenSky state vectors** | ❌ **beyond 1 h** (F4) | None. This is why the collector is the highest-criticality component *on the live path* |
| **Historical state vectors** | ✅ **fully [REVISED v2.0]** | **OpenSky sample archive (F21) — free, keyless, re-downloadable at any time.** Trino dependency eliminated |
| METAR/TAF, live | ✅ 30 days | aviationweather.gov API |
| METAR, historical | ✅ decades | IEM ASOS archive (F24) |
| Reference data | ✅ | Re-download; versioned |
| OPDI events | ✅ | Parquet download |
| EUROCONTROL published | ✅ | CSV download |
| **All derived data** | ✅ **always** | Re-run from raw — the core design property |

### 50.2 Mechanisms

**[REVISED — CLI, not an orchestrator, in V1.]** Every command is date-partitioned (`--day`) and optionally
airport-scoped (`--airport`), so a "backfill" is a loop over dates. Each run is:

- **Idempotent** — deterministic IDs (UUIDv5 from immutable inputs) + `ReplacingMergeTree` on
  `(id, processed_at)` + deterministic object names. **This never came from the orchestrator.**
- **Observable** — every command writes a `run_ledger` row: command, partition, `method_version`, status,
  rows in/out/quarantined, duration.
- **Restartable** — partition granularity means a failure re-runs one day, not the corpus.
- **Auditable** — `method_version` and `processed_at` on every derived row answer "which algorithm produced
  this number?".

```bash
for d in 2022-01-10 2022-02-14 2022-03-14; do make reconstruct DAY=$d; done
```

Post-V1, Dagster replaces the loop and adds dependency resolution, retry policy and a lineage UI. The
guarantees above are **unchanged** by that migration, because none of them depend on the scheduler — which is
precisely why deferring it is safe.

### 50.3 Online / backfill isolation

Backfills write to the same tables but always carry a distinct `processed_at`; `ReplacingMergeTree` resolves
to the newest. Online processing only ever touches partitions ≥ today − 1. Backfills of older partitions
therefore cannot race with it. Where a re-run must touch today's partition, the `run_ledger` is checked for an
in-flight row on `(command, partition_key)` and the run refuses to start — a lock built from the table that
already exists, rather than from a scheduler.

### 50.4 Algorithm changes

Changing a detection algorithm bumps `method_version`. The recomputation is a backfill; old rows are retained
until the new version passes Tier A. This makes it possible to **quantify the effect of an algorithm change on
every published metric** before adopting it — the difference between an experiment and a guess.

```mermaid
flowchart LR
    A["Algorithm change<br/>method_version v2"] --> B["Backfill 30 days<br/>into shadow partition"]
    B --> C["Tier A validation<br/>v1 vs v2 vs OPDI"]
    C --> D{"v2 better?"}
    D -- yes --> E["Full backfill<br/>+ promote v2"]
    D -- no --> F["Discard v2<br/>keep the evidence"]
```

---

## 51. Disaster Recovery

| Scenario | RPO | RTO | Procedure |
|---|---|---|---|
| Collector host destroyed | ≤ 15 min (§22.3) | ~2 h | Re-image on new hardware; `docker compose up`; SAS from Key Vault |
| Local disk failure | ≤ 15 min | ~1 h | Same; raw in Blob is intact |
| ClickHouse corruption | **0** | ~4 h | Drop and rebuild from Blob — the reason the raw zone exists |
| Blob container deleted | 0 with soft delete | ~1 h | Restore soft-deleted blobs; delete lock should have prevented it |
| **Azure credit exhausted** | 0 | minutes | **Subscription is disabled, not charged (F15).** Collector keeps spooling locally (~640 days headroom); uploads resume when credit renews. **This is a real scenario, not a hypothetical** |
| Repository lost | 0 | ~1 h | GitHub + local clones |
| Terraform state lost | 0 | ~2 h | State is versioned in Blob; worst case `terraform import` |

**Restore drill:** rebuilding ClickHouse from Blob is exercised at least once per phase and the wall-clock
time recorded. An untested restore is not a restore.

---

## 52. Testing Strategy

```
          ▲  few, slow, high confidence
    E2E   │  raw fixtures → metrics, 2 scenarios
   ───────┼──────────────────────────────
   Data   │  dbt tests + quality checks
   ───────┼──────────────────────────────
Integration│ ClickHouse, Azurite, spool recovery
   ───────┼──────────────────────────────
 Contract │  recorded vs live source schemas
   ───────┼──────────────────────────────
   Unit   │  geodesy, sessionisation, detection, ASMA
          ▼  many, fast
```

### 52.1 Unit
Haversine and bearing against published reference pairs; pressure-altitude correction; sessionisation
boundaries; touchdown interpolation on hand-built series; runway assignment incl. the parallel-runway
ambiguity case; holding detection on synthetic racetracks; reference-time percentile incl. every fallback
level; robust z-score with MAD = 0.

### 52.2 Contract
Recorded fixtures from every source; a scheduled job fetches live and diffs against the contract, alerting on
drift **without failing the build** (a source change must not break CI on an unrelated PR).

### 52.3 Integration
ClickHouse in a service container: schema migrations, dictionary loading, MV correctness.
Azurite for Blob: upload, MD5 verification, checkpointing, idempotent re-upload.
**Spool crash recovery: kill -9 mid-append, restart, assert the last valid frame is recovered and the
truncated partial frame is discarded.**

### 52.4 End-to-end
Two scenarios from raw fixtures to published metrics: a benign afternoon and a degraded afternoon with
holding. Assert exact expected ASMA values and exactly one detected event.

### 52.5 Data
dbt tests: not-null, accepted values, referential integrity to reference dictionaries, plus the §27.1 domain
checks as singular tests.

### 52.6 ML (post-V1)
Leakage test (a feature computed with future data must change results — if it does not, the pipeline is not
reading what it claims); train/serve consistency (identical features from both paths on the same timestamp);
reproducibility (same seed and data → identical metrics).

### 52.7 Infrastructure
`terraform validate` + `tflint` + `checkov`; a burst environment applied and destroyed in CI on a schedule,
asserting the destroy leaves no billable resource.

### 52.8 Failure injection
Source timeout; 429 with retry-after; malformed JSON; duplicate records; out-of-order arrivals; ClickHouse
unavailable mid-load; Blob 503; disk full; SIGKILL mid-write; expired SAS; clock skew ±5 min.

**Synthetic data is confined to tests.** No metric, chart or claim is ever computed from synthetic data.

---

## 53. Performance Testing and 54. Benchmark Plan

### 53.1 Targets to measure (all currently unmeasured)

| Metric | Target | Method |
|---|---|---|
| Poll → spool durable | ≤ 500 ms p95 | instrument the collector |
| Segment upload | ≤ 10 s p95 for 32 MB | instrument the uploader |
| Ingest (archive → ClickHouse), 1 corpus day | ≤ 5 min | timed `airops ingest`, from `run_ledger` |
| Reconstruction, 1 corpus day | ≤ 5 min | timed `airops reconstruct` |
| **Per-row Pydantic vs Arrow, 100 k rows** | **measure the ratio** | ADR-021 experiment (learning doc 01) |
| ClickHouse interval query, 1 day | ≤ 200 ms p95 | `clickhouse-benchmark` |
| ClickHouse ASMA aggregation, 90 days | ≤ 2 s p95 | `clickhouse-benchmark` |
| API `/state` | ≤ 500 ms p95 | `k6`, 10 concurrent |
| API `/trajectory` | ≤ 1 500 ms p95 | `k6` |
| Full 30-day backfill | ≤ 2 h | timed |
| ClickHouse rebuild from Blob | ≤ 4 h | DR drill |

### 53.2 Benchmark discipline

Fixed hardware, recorded specification, three runs, median reported with min/max. Every published number
carries date, commit SHA, hardware and dataset size. **No benchmark number appears anywhere until measured**
— enforced by the §47.1 honesty check.

### 53.3 Sensitivity analyses (a deliverable, not an afterthought)

| Parameter | Sweep | Question |
|---|---|---|
| Poll cadence | 15 / 20 / 25 / 40 / 60 s | How much event-timing accuracy does each credit buy? **This directly justifies §21.1** |
| Session gap | 600 / 900 / 1200 s | Leg splitting/merging rate vs OPDI flight lists |
| Reference percentile | 10th / 20th / 30th | Effect on Tier B bias |
| Reference window | 30 / 60 / 90 / 180 d | Stability vs seasonal responsiveness |
| Holding window | 180 / 240 / 300 s | Detection rate vs false positives |
| Detector threshold | z ≥ 1.5 / 2.0 / 2.5 | Event count vs Tier C rank correlation |

---

## 55. Cost Model

All figures **[list price]**, EU region, to be re-verified in Phase 0.

### 55.1 The rejected always-on Azure VM — costed in full

| Item | Monthly |
|---|---|
| B2pts v2 (2 vCPU / 1 GiB Arm) @ $0.0084/h × 730 | $6.13 |
| OS managed disk, Standard HDD S4 32 GiB | $1.54 |
| **Standard public IP** @ ~$0.005/h — mandatory (F17); NAT Gateway would be ~$32 | $3.65 |
| Blob hot LRS ~5 GB @ $0.018/GB | $0.09 |
| Blob write operations (720 uploads/mo @ $0.05/10k) | ~$0.01 |
| Key Vault standard ($0.03/10k ops) | ~$0.01 |
| Log Analytics (≤5 GB/mo free) | $0.00 |
| Egress (≤100 GB/mo free) | $0.00 |
| **Total** | **≈ $11.4/mo → $137/yr** |

**$137/yr exceeds the $100 student credit — it runs dry at ~8.7 months.** This is the arithmetic that
rejected the option, and it is exactly the ancillary-cost analysis that gets skipped in most designs: the VM
itself is only 54 % of the bill.

### 55.2 The selected posture

| Item | Monthly |
|---|---|
| Residential collector host — electricity (~5 W continuous) | **~€1–2** (not cloud spend) |
| Blob hot LRS raw zone, growing ~40 MB/day (5 GB free tier covers ~4 months) | $0.00 → ~$0.27 at 1 year |
| Blob operations (~2 900 writes/mo) | ~$0.02 |
| Key Vault | ~$0.01 |
| **Recurring Azure spend** | **≈ $0.30/mo, drawn from the $100 credit** |
| **Recurring personal spend** | **€0 — structurally enforced (F15)** |
| Burst environments | ~$3–8 each, ~12–20 available per year |

### 55.3 Cost controls

Azure Budget at $20/$50/$75 of the annual credit with email alerts; a scheduled job that alerts if any burst
resource group is older than 48 h; `terraform destroy` in the burst workflow's teardown step; Blob lifecycle
policy moving raw older than 90 days to Cool (≈ 45 % cheaper); and the structural backstop that **Azure for
Students disables rather than charges** (F15).

### 55.4 What happens at €0

Credit exhaustion disables the subscription. The collector **keeps spooling locally** with ~640 days of disk
headroom, and uploads resume on renewal. **Acquisition — the only irreplaceable function — is not coupled to
the credit balance.** That is a direct payoff of the §17 split.

---

## 56. Local Development and 57. Environment Strategy

### 56.1 Local stack

`docker compose up` brings: **ClickHouse, the API, the UI, Prometheus and Grafana** — five services, no
orchestrator. Bootstrap: `make bootstrap` → deps, pre-commit hooks, ClickHouse migrations, seeded reference
data, and a small raw fixture so a new clone produces real metrics without any credentials.

Pipeline stages run as CLI commands rather than services, which keeps the inner loop fast: `make reconstruct
DAY=…` re-runs one stage in seconds without restarting anything.

### 56.2 What must be cloud

Only two things: **durable raw storage** and **demonstrating IaC-managed deployment**. Everything else — all
processing, all analytics, all serving, the entire ML lifecycle later — runs locally. This is not a
compromise; at this data size it is the correct place to run it.

### 56.3 Fixtures

A committed 24-hour raw sample (a few MB, real OpenSky data, licence-compatible) makes the whole pipeline
runnable offline. Golden-file tests pin exact expected outputs so an algorithm change shows up as a diff.

---

## 58. Repository Structure

**Monorepo.** For one engineer, cross-cutting changes (contract + collector + schema + dbt model) must be
atomic; multi-repo would turn every such change into a coordinated release.

```text
airops/
├── README.md                      # measured numbers only
├── project_description.md         # this document
├── Makefile                       # bootstrap, test, run, backfill
├── docker-compose.yml
├── airops/
│   ├── contracts/                 # models.py (Pydantic) + arrow_schema.py + adapter.py — FROZEN
│   ├── core/                      # geodesy, identity, trajectory, lifecycle, asma, confidence
│   │                              #   PURE. No I/O. Import-linter forbids infra imports
│   ├── adapters/                  # OpenSkySample, OpenSkyLive, IEM, OPDI, EUROCONTROL, OurAirports
│   ├── storage/                   # ClickHouse client, insert_arrow, run_ledger
│   ├── validation/                # Tier A / B1 harnesses
│   └── cli/                       # ingest · reconstruct · events · calibrate · metrics · validate · replay
├── services/
│   ├── collector/                 # poller + WAL spool + uploader. NO shared deps
│   ├── api/                       # FastAPI read layer
│   └── ui/                        # 3 React screens
├── migrations/                    # ClickHouse DDL
├── analytics/
│   ├── dbt_airops/                # marts, tests, docs
│   └── notebooks/                 # DuckDB ad-hoc analysis
├── infrastructure/                # Terraform (§45.1)
├── observability/                 # Prometheus rules, Grafana dashboards as code
├── tests/                         # unit, contract, integration, e2e, failure injection
├── benchmarks/                    # harnesses + dated results
├── fixtures/                      # 24h raw sample + golden files
└── docs/
    ├── adr/                       # ADR-001 … ADR-014
    ├── runbooks/
    └── measurements/              # Phase 0 findings, sensitivity analyses
```

`pipelines/core/` holds the pure algorithms with no I/O — the most-tested, most-reused code, and the part
worth showing an interviewer.

---

## 59. ADR Plan

| ADR | Decision | Status |
|---|---|---|
| 001 | Azure as platform of record — Students credit + €0 constraint, not technical superiority | accepted |
| 002 | **No stream broker.** ~15 rows/s; the spool file provides durability | accepted |
| 003 | ClickHouse for analytics + serving — workload fit and learning, **explicitly not scale** | accepted |
| 004 | Raw immutable Blob + rebuildable ClickHouse (split on recoverability) | accepted |
| 005 | Micro-batch over streaming — event inference needs a trailing window | accepted |
| 006 | **Kubernetes deferred to post-V1, adopted as a skills investment**, not a scale requirement | accepted |
| 007 | Raw retained indefinitely; observations TTL 90 days | accepted |
| 008 | UTC canonical; `time_position` is event time | accepted |
| 009 | Flight identity is a synthesised leg; callsign never a key | accepted |
| 010 | ML deferred to post-V1; batch inference when it arrives; no model server | accepted |
| 011 | **Acquisition runs on a residential host** because OpenSky may block hyperscaler IPs (F5) | accepted, **gated by G1** |
| 012 | 25 sq° bbox at 25 s over 48 sq° at 60 s — resolution beats airport count | accepted |
| 013 | No PostGIS; ClickHouse geo + offline Shapely | accepted |
| 014 | Dagster chosen partly *because* it is already known — learning budget spent on gaps | **superseded by 020** |
| **015** | **Dual-path architecture: historical archive and live collection converge on one canonical observation model** (§17b) | accepted, v2.0 |
| **016** | **`CanonicalObservation` is the single integration point; no downstream code may branch on `source`** — enforced by equivalence test and import-linter | accepted, v2.0 |
| **017** | **ASMA reference times come from a versioned calibration corpus, not a trailing window** — removes the 90-day cold start and makes metrics reproducible (§33.2) | accepted, v2.0 |
| **018** | **Mondays-only corpus accepted as a known limitation**; Tier B2 consequently reported as preliminary rather than pass/fail (§27.2) | accepted, v2.0 |
| **019** | **Historical replay paces a virtual clock rather than emitting at wall-clock-scaled rates** — determinism over realism. **V1 ships `--speed max` only**; pacing is post-V1 (§17b.5) | accepted, v2.0 |
| **020** | **No orchestrator in V1.** Explicit CLI + Make + `run_ledger`. Dagster is already mastered: integration cost without new learning, and idempotency comes from deterministic IDs + `ReplacingMergeTree`, not the scheduler (§16.5) | accepted, v2.1 |
| **021** | **Arrow/Polars for bulk, Pydantic for contract.** Per-row model instantiation costs ~30–60 s and ~10× memory per corpus day, per iteration. One schema, two representations, kept honest by `test_schema_parity` (§16.5b) | accepted, v2.1 |
| **022** | **ASMA calibration simplified to `(airport, entry_sector)`**, optionally + runway where n ≥ 30. Wake stratification and the 5-level ladder are post-V1 (§33.2) | accepted, v2.1 |
| **023** | **Three UI screens.** Network and incident views fold into the Airport screen (§41) | accepted, v2.1 |

---

## 60. Runbooks

Each in `docs/runbooks/` with: symptom, impact, diagnosis, resolution, prevention, escalation.

| Runbook | Trigger | First action |
|---|---|---|
| **OpenSky unavailable** | poll failures > 5 min | Check status and whether the failure is 401 (token), 429 (quota) or connection — **three different problems** |
| **OpenSky quota exhausted** | credits ≥ 4 000 before 23:00 UTC | Confirm the governor engaged; find the leak (usually a retry storm or a duplicate process) |
| **OpenSky blocked (403 from host IP)** | sustained 403 | Fail over to the alternate host; open a dialogue with OpenSky; **this is the F5 scenario** |
| **Weather source unavailable** | METAR age > 2 h | Switch to cache files; mark detections reduced-confidence |
| **Ingestion behind schedule** | derived freshness > 30 min | Check `run_ledger` for a stuck `running` row, then ClickHouse, then disk |
| **ClickHouse unavailable** | API 503 | Restart; if corrupt, rebuild from Blob (§51) — **rehearsed, not improvised** |
| **Corrupted partition** | quality checks fail on one day | Drop the partition; re-run the backfill for that date |
| **Failed deployment** | smoke test fails | Redeploy the previous SHA; **collector first** |
| **Failed re-run** | `run_ledger` row with `status='failed'` | Inspect logs; re-run that single `--day`; verify counts match a clean run |
| **Spool not draining** | sealed segments growing | Check SAS expiry (most likely), then network, then Blob status |
| **Disk pressure** | free < 20 % | Verify uploads; extend disk. **Never delete raw** |
| **Cost anomaly** | budget alert | Find the resource group; if it is a stale burst, `terraform destroy` |
| **Azure credit exhausted** | subscription disabled | Confirm the collector is still spooling (it should be); plan renewal |

---

## 61–63. MVP / V1 / Stretch **[REVISED v2.0]**

### 61. MVP — the smallest thing that proves the thesis

Historical adapter → canonical observations in ClickHouse · sessionisation into legs · touchdown detection ·
**Tier A comparison against OPDI on one corpus day**.

**Proves:** raw open surveillance data can be reconstructed into operational events whose timing agrees with
an independently-produced authority dataset. **Success:** a Tier A table with a real match rate and Δt
distribution, from real data. Nothing else in the project matters if this fails.

### 62. V1 — portfolio-ready, seven days

MVP plus: ASMA 40 NM entry · runway assignment · QNH correction · versioned reference-time calibration corpus
· additional ASMA time · 15-min airport intervals · weather join · degradation logic · **Tier A + B1 + B2 +
C** · cadence sensitivity · dbt marts · read API · **four** UI screens incl. Validation · live collector with
WAL feeding the same canonical model · historical replay · Terraform-provisioned Azure · CI · observability ·
the full `docs/learning/` package.

**Execution detail:** [`execution_plan_7days.md`](execution_plan_7days.md). **Completion criteria:** §71.

> **Removed from V1 in v2.0:** the ≥ 60-day continuous-collection requirement, the ≥ 12-airport-month Tier B
> requirement, the 90-day reference window, seasonal-baseline accumulation, and any Trino dependency.
> Each was a *calendar* requirement masquerading as a quality requirement. The replacements — event counts,
> day-matched comparisons and a versioned calibration corpus — measure the same underlying quality without
> requiring time to pass.

### 63. Stretch — only after V1 is excellent **[POST-V1]**

Nowcasting ML (§34.2) · AKS with GitOps (§46.2) · adsb.lol secondary with cross-source dedup · departures and
taxi-out · EDDF via a second bbox · long-horizon live collection to recalibrate the reference corpus against
recent data · network delay propagation · promoting Tier B2 to a validated result with a full-month corpus.

**Anti-scope-explosion rule:** no stretch item begins until every §71 criterion is met and measured. A
completed, validated, four-airport system beats a half-built twelve-airport one — and the Validation screen
is what makes that credible.

---

## 64–65. Implementation Roadmap and Phase Exit Criteria **[SUPERSEDED — see below]**

> ### ⚠ The active roadmap is [`execution_plan_7days.md`](execution_plan_7days.md)
>
> The seven-day plan supersedes the phase plan below for V1. Use `execution_plan_7days.md` for day-by-day
> objectives, agent work packages, commands, verification steps and exit criteria.
>
> **The phase plan below is retained deliberately, relabelled as the *post-V1 production evolution*.** It
> remains the correct shape for maturing AirOps beyond the seven-day build — longer collection horizons,
> broader validation samples, recalibration against recent data, and the operational hardening that only
> calendar time can provide. Read it as "what this becomes over three months", not "what to do on Monday".
>
> **Mapping from the phase plan to the 7-day plan:**
>
> | Phase (3-month) | 7-day equivalent | What changed |
> |---|---|---|
> | Phase 0 — source validation | Day 1 Hour 0 | Gate G1 is now optional; the sample archive removed the Azure-IP dependency from the critical path |
> | Phase 1 — reliable acquisition | Day 2–3 parallel track | No longer blocking: historical data unblocks development |
> | Phase 2 — storage/normalisation | Day 1–2 | Unchanged in substance |
> | Phase 3 — reconstruction | Day 2–3 | Unchanged; still the core contribution |
> | Phase 4 — metrics + detection | Day 4 | Reference times now from a versioned corpus, not a trailing window |
> | Phase 5 — delivery | Day 5 | Five screens → four; incident view folded into airport detail |
> | Phase 6 — cloud/IaC | Day 6 | Time-boxed; burst compute is the first cut |

### Phase 0 — Source validation and gates (20 h) **[POST-V1 reference]**

**Objective:** replace assumptions with measurements before building anything.
**Work:** OAuth2 client + token refresh; **gate G1** (200 authenticated calls from an Azure IP over 24 h);
measure aircraft counts, response size and credit burn at 15/25/40/60 s; download and inspect OPDI, EUROCONTROL
and OurAirports; submit Trino (A1) and Azure for Students (A2) applications; confirm licences (A3).
**Introduces:** OAuth2, the sources, measurement discipline.
**Exit:** `docs/measurements/phase0.md` with real numbers replacing A4; G1 decided and ADR-011 confirmed or
revised; cadence chosen from measured data.

### Phase 1 — Reliable acquisition (40 h)

**Objective:** never lose data again.
**Work:** poller with adaptive cadence and credit governor; **spool with framing, fsync, rotation, sealing**;
idempotent uploader with checkpointing; crash-recovery logic; weather collector; contracts; retry/backoff/
circuit-breaker; Prometheus metrics; **failure-injection tests incl. SIGKILL mid-write**.
**Introduces:** WAL design, durability contracts, resilience patterns.
**Exit:** **7 consecutive days at ≥ 99 % acquisition completeness**; kill -9 recovery test passes; loss bound
demonstrated empirically; raw in Blob.

### Phase 2 — Storage and normalisation (25 h)

**Objective:** raw becomes queryable, reproducibly.
**Work:** ClickHouse schema; Dagster partitioned compaction; dedup; plausibility filter and quarantine;
reference data loading with version pinning; OSM polygon preprocessing; DuckDB validation notebook.
**Introduces:** ClickHouse, MergeTree, partitioning, TTL, dictionaries, Dagster partitions.
**Exit:** any date range rebuildable from Blob with **identical row counts across runs** (idempotency proven);
quality checks running; 30-day backfill under 2 h.

### Phase 3 — Trajectory reconstruction (45 h) — the core contribution

**Objective:** turn observations into flights and events.
**Work:** sessionisation; outlier rejection; gap annotation; pressure-altitude correction; lift-off and
touchdown detection; runway assignment; 40 NM crossing; holding detection; confidence scoring; **Tier A
harness against OPDI**.
**Introduces:** geospatial computation, temporal inference, external validation.
**Exit:** **Tier A thresholds met** — touchdown median |Δt| ≤ 30 s, p95 ≤ 120 s, match rate ≥ 90 % over
≥ 5 000 matched events across ≥ 3 airports. If not met, the algorithm is iterated — **the phase does not end
by lowering the threshold.**

### Phase 4 — Metrics and detection (35 h)

**Objective:** produce the numbers the product exists for.
**Work:** ASMA transit and entry sectors; reference-time model with the fallback ladder; additional ASMA time;
interval aggregates via materialised views; weather join; dbt marts and tests; robust baselines; degradation
detector with evidence assembly; **Tier B and Tier C harnesses**.
**Introduces:** dbt, materialised views, statistical detection.
**Exit:** **Tier B ρ ≥ 0.7 and |bias| ≤ 0.5 min/arrival over ≥ 12 airport-months**; Tier C rank correlation
reported with its "cannot prove" clause; sensitivity analyses (§53.3) documented.

### Phase 5 — Delivery (20 h)

**Objective:** make it usable and make its trustworthiness visible.
**Work:** FastAPI endpoints with provenance metadata; five screens; gap and confidence rendering; k6 latency
measurement.
**Introduces:** API design under a provenance contract, operator UX.
**Exit:** five screens on real data; measured p95 within §14; **Validation screen live**.

### Phase 6 — Cloud, IaC and operations (30 h)

**Objective:** manage infrastructure as code and prove operational ownership.
**Work:** Terraform modules and the two environments; OIDC-federated CI; budgets and alerts; burst apply →
measure → destroy; Grafana dashboards as code; runbooks; **DR drill: rebuild ClickHouse from Blob, timed**.
**Introduces:** Terraform, Azure IAM, SAS scoping, budget control, GitOps-style promotion.
**Exit:** `terraform apply` from zero reproduces the environment; burst destroy leaves no billable resource;
DR drill completed with a recorded time; all runbooks written; **measured cost recorded**.

### Buffer (20 h)

Phase 3 is the most likely to overrun. The buffer is assigned to it by default.

---

## 66–67. Risks and Mitigations

| # | Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|---|
| R1 | **OpenSky blocks the collector IP** (F5) | Medium | High | G1 gate; residential primary; adsb.lol fallback designed; ADR-011 revisitable |
| R2 | **Tier A fails — event timing worse than ±30 s** | Medium | High | Sensitivity analysis on cadence; higher daytime rate using the reserve; **worst case, report the achieved accuracy honestly and lower the claim, not the standard** |
| R3 | Trino access refused (A1) | Medium | Low | V1 never depends on it; OPDI supplies history |
| R4 | ADS-B coverage too thin for reliable touchdown | Low | High | Anchor airports are in the densest receiver region in the world; Phase 0 measures coverage before committing |
| R5 | **Tier B bias too large** — our ASMA does not track EUROCONTROL's | Medium | Medium | Expected and characterised, not hidden; the fallback is to report bias as a finding. **A well-characterised bias is a result** |
| R6 | Phase 3 overruns | **High** | Medium | 20 h buffer pre-assigned; Phases 5–6 can compress; holding detection is the first thing cut |
| R7 | Collector host fails while unattended | Medium | Medium | ≤15 min loss bound; alerting; a spare device is €35 |
| R8 | Azure credit exhausted | Low | Low | Budget alerts; acquisition is decoupled from credit (§55.4) |
| R9 | Scope creep into ML/K8s | **High** | High | Explicitly deferred here with reasons; the anti-scope rule in §63 |
| R10 | Home internet outage | Medium | Medium | Data lost for the duration — unrecoverable and reported as a gap. Mobile-tether failover is documented but not automated |
| R11 | Source schema change | Low | Medium | Contracts with `log_and_pass` on additive changes; **acquisition never stops on a contract breach** (§26.2) |
| R12 | Reference-time model degenerates to L5 fallback | Medium | Medium | `airops_reference_group_fallback_level` metric; alert on sustained L4/L5 |

---

## 68. Open Questions

| # | Question | Blocks | Resolution |
|---|---|---|---|
| **OQ-9** | **How many OPDI events are eligible at our four airports on the corpus Mondays?** | **Tier A — the whole project.** The answer *sets* the sample target rather than passing or failing a fixed one | **Day 1, `airops opdi-census`. Highest-priority open question** (A6) |
| **OQ-10** | What is inside the `.csv.tar` archives? | The Day-1 parser | `tar tvf`, Day 1 Hour 0 (A7) |
| **OQ-11** | Does IEM carry EHAM/EBBR/EDDL/EDDK? | QNH correction quality | Day 1 (A8); fallback NOAA ISD |
| **OQ-12** | How much does event timing degrade from 10 s → 25 s → 60 s sampling? | Live-mode cadence justification | **Measured Day 3** — turns §21.1 reasoning into evidence |
| **OQ-13** | Are Monday-derived reference times representative of other weekdays? | Tier B2 interpretation, live applicability | Unresolvable with this corpus. Stated as a limitation (F25); partially probed by Tier B1 |
| OQ-1 | Does OpenSky answer from Azure IPs? | Fallback host only — **no longer on the critical path** | Optional; the sample archive removed the dependency |
| ~~OQ-2~~ | ~~Trino research access~~ | **RESOLVED — dependency eliminated** (F21) | n/a |
| OQ-3 | **Is any event-level ATFM ground truth obtainable?** (NM B2B or a regulation archive) | **Upgrading Tier C** | Enquiry; if obtained, lead time becomes measurable and Tier C is promoted |
| OQ-4 | Do the Azure free-tier grants stack with Students? | Cost detail only | Empirical, Day 6 |
| OQ-5 | Exact redistribution terms for ansperformance.eu | Whether files can be committed | Read terms, Day 1 |
| OQ-6 | Is OPDI's holding algorithm comparable enough to benchmark against? | Holding validation tier | Read methodology, Day 3 (A5) |
| OQ-7 | Real coverage ratio at the four airports below 3 000 ft | Touchdown reliability | **Now directly measurable via Tier B1** |
| OQ-8 | Which reference percentile minimises Tier B2 bias? | ASMA calibration | Sensitivity analysis, Day 4 |

---

## 69. Learning Objectives

Mapped to what the portfolio does **not** already demonstrate.

| Objective | Where it is exercised | Evidence produced |
|---|---|---|
| Cloud architecture on a real constraint | §42, §43, Phase 6 | Working Azure environment, measured cost |
| Infrastructure as code | §45, Phase 6 | Terraform modules; zero-to-running apply |
| Cloud IAM and credential scoping | §44, Phase 1/6 | SAS scoping, OIDC CI, no stored secrets |
| Columnar/OLAP engineering | §23, §25, Phase 2 | ClickHouse schema, MVs, TTL, measured queries |
| Analytics engineering with dbt | §16.5, Phase 4 | dbt project with tests and docs |
| Geospatial-temporal processing | §31, §30, Phase 3 | Event detection with quantified timing agreement |
| **Durability under an unbackfillable source** | §22, Phase 1 | A WAL with a proven loss bound |
| **External validation discipline** | §27.2, Phases 3–4 | Three-tier validation with pre-registered thresholds |
| Observability and SLOs | §14, §48 | Dashboards, SLI measurements, four alerts |
| Operational ownership | §60, §51 | Runbooks; a timed DR drill |
| Cost engineering | §55 | The arithmetic that rejected a $137/yr option |
| Production ML *(post-V1)* | §34–39 | Walk-forward evaluation vs four baselines |

**Explicitly not a goal:** maximising the technology count. The document rejects more technologies than it
adopts, and §16.6 is as important to the learning as any component that made it in.

---

## 70. Expected Portfolio / CV Value

What can be claimed at V1, with evidence:

- Built a data platform on a source that **cannot be backfilled**, with a durability contract stating a
  maximum loss of one poll interval, **demonstrated by fault injection**.
- Reimplemented a **published EUROCONTROL performance metric** from raw ADS-B and validated it against the
  publishing authority's own figures.
- Validated event detection against **an independent implementation** at a stated timing agreement, and
  documented why agreement is an upper bound on accuracy rather than a proof of it.
- Ran continuous acquisition for ≥ 60 days at a **measured** completeness rate.
- Managed cloud infrastructure entirely as code at a **measured** recurring cost of ~$0.30/month against a €0
  personal-spend constraint.
- **Rejected Kafka, Flink, Spark, Iceberg and Kubernetes with a measured throughput figure**, and can defend
  each rejection.

That last point is the most valuable interview material in the project. Most candidates justify what they
added; being able to justify what you refused to add — with a number — is rarer and reads as more senior.

**Not claimable:** production scale, high availability, commercial readiness, or any accuracy figure the
validation tiers cannot support.

---

## 71. Definition of Done **[REVISED v2.0 — no criterion depends on time passing]**

> Authoritative copy: **§9 of [`execution_plan_7days.md`](execution_plan_7days.md)**. **15 criteria**, each
> serving one gate: real data · reconstruction · external validation · airport metrics · live path · IaC ·
> understanding.

| # | Criterion | Gate |
|---|---|---|
| 1 | ≥ 1 corpus Monday ingested (target 3), bbox-filtered, reference data and METAR loaded | Real data |
| 2 | **Eligible OPDI event population measured and published** (`opdi-census`, Day 1) | Real data |
| 3 | Canonical model implemented; **Arrow/Pydantic schema-parity test green** | Real data |
| 4 | Flight legs and trajectories reconstructed; **gaps explicit, never interpolated** | Reconstruction |
| 5 | Touchdown and ASMA entry inferred with confidence and `method_version` | Reconstruction |
| 6 | **Tier A: eligible / detected / matched / unmatched published**, with median and p95 Δt | **Validation ⭐** |
| 7 | **Tier A sample:** ≥ 1 000 matched touchdowns across ≥ 3 airports, or ≥ 80 % of eligible; **timing thresholds unchanged from pre-registration** | **Validation ⭐** |
| 8 | **Cadence sensitivity measured** (10 s / 25 s / 60 s) | Validation |
| 9 | **Tier B1: daily arrivals vs EUROCONTROL daily traffic, same dates** | Validation |
| 10 | Additional ASMA time from a **versioned reference corpus**, sample counts published | Airport metrics |
| 11 | 15-min intervals with weather and coverage; **one airport-day replayable via `--speed max`** | Airport metrics |
| 12 | **Live OpenSky enters the same canonical model**; equivalence test green; collector survives `kill -9` within its loss bound | Live path |
| 13 | **Reprocessing idempotent**; ClickHouse and dbt used meaningfully; **3 UI screens** on real data | Metrics / live |
| 14 | **`terraform apply` from zero; destroy leaves nothing billable; €0 personal recurring spend** | IaC |
| 15 | **5 learning docs + 7 checkpoints; ledger empty; README numbers all measured; no synthetic business data** | **Understanding ⭐** |

**Tier B2 and Tier C are absent by design** — optional, preliminary, and permitted never to block V1.

**What was removed, and why it was safe to remove:**

| Removed v1.0 criterion | Why it was a calendar requirement, not a quality requirement |
|---|---|
| ≥ 60 consecutive days of acquisition | Measured *duration*, not correctness. Replaced by #10: acquisition works and its loss bound is proven |
| Tier B ≥ 12 airport-months | Measured *sample accumulation*. Replaced by #6 (day-matched, stronger) and #7 (B2 honestly preliminary) |
| DR drill timed | Valuable but not provable in seven days at meaningful scale. Kept as the ClickHouse-rebuild-from-raw path, exercised informally |
| 13 runbooks | Reduced to 5 covering the realistic failure modes. The rest were speculative |
| API p95 SLO over rolling 7 days | Replaced by a point-in-time measured benchmark; a rolling SLO needs a rolling window |

---

# Final Recommended Stack

| Layer | Choice | One-line justification |
|---|---|---|
| Acquisition host | **Residential always-on device** | OpenSky may block hyperscaler IPs (F5); €0; full control — gated by G1 |
| Acquisition fallback | **Azure Functions Consumption** | Fits entirely in the free grant, if G1 passes |
| Durability | **Azure Blob (ADLS Gen2)** | Off-site durability for the one irreplaceable asset, ~$0.27/mo |
| Spool | **Custom framed-NDJSON WAL** | fsync-per-poll gives a provable loss bound; no broker needed at 15 rows/s |
| Raw format | **Hive-partitioned Parquet + zstd** | Replayable, readable by every tool, no catalog to run |
| Analytics + serving | **ClickHouse (single node)** | Analytical + time/geospatial fit and learning value — **not** scale |
| Ad-hoc analysis | **DuckDB** | Zero-ops querying of Parquet in notebooks |
| Bulk data representation | **Polars / Apache Arrow** | Vectorised parse, filter and sessionisation; zero-copy `insert_arrow`; ~30–60 s and ~10× memory saved per corpus day vs per-row Pydantic (ADR-021) |
| Contracts + boundary validation | **Pydantic** | Human-readable definition of truth, API models, and sample validation — **not** a per-row runtime cost |
| Orchestration | **CLI + Make + `run_ledger`** (Dagster post-V1) | Idempotency comes from deterministic IDs and `ReplacingMergeTree`, not a scheduler (ADR-020) |
| Transformation | **dbt-clickhouse (marts only)** | Real CV gap; applied only where SQL is the right tool |
| Algorithms | **Python (pure, I/O-free `pipelines/core`)** | The original contribution, maximally testable |
| Geospatial | **ClickHouse geo + offline Shapely/GeoPandas + H3** | Avoids a second database for `pointInPolygon` |
| API | **FastAPI, read-only** | Known, fast, OpenAPI for free; read-only cannot corrupt state |
| UI | **React + charts, static** | Sufficient; polish is explicitly last |
| Observability | **Prometheus + Grafana + OpenTelemetry** | Free, self-hosted, transferable |
| IaC | **Terraform (azurerm)** | Portable; native state locking via blob leases |
| Secrets | **Key Vault + user-delegation SAS + OIDC in CI** | No long-lived secret anywhere |
| CI/CD | **GitHub Actions + GHCR** | Free; OIDC to Azure; includes the honesty check |
| ML *(post-V1)* | **LightGBM + MLflow, batch inference** | Quantile outputs; no model server for 12 predictions/tick |
| Kubernetes *(post-V1)* | **AKS Free tier + spot node, ephemeral** | $0 control plane; adopted as a skills investment, per ADR-006 |

---

# Final Recommended Architecture

> **Two paths converge on one model.** The historical path streams OpenSky's free weekly state-vector
> archives — 10-second resolution, 2022 Mondays that OPDI independently covers — filtering to a 25 sq° box
> over Amsterdam, Brussels, Düsseldorf and Cologne *during* extraction with Polars, casting to a frozen Arrow
> schema. The live path runs a poller on a residential always-on host (OpenSky blocks datacentre IPs) sampling
> the same box every 25 s by day and 60 s by night — 2 952 of 4 000 daily credits — framing, CRC'ing and
> **fsyncing every response to a write-ahead spool before anything else happens**, bounding worst-case loss to
> one poll interval, then uploading sealed segments idempotently to Azure Blob. Both paths emit the same
> `CanonicalObservation`, and **an equivalence test proves no algorithm can tell them apart.**
>
> Downstream, explicit CLI commands — each writing a `run_ledger` row — vectorise the volume and keep the
> intelligence readable: Polars dedupes, filters and sessionises millions of rows into flight legs; plain
> Python then infers 40 NM ASMA entry and touchdown per leg, correcting pressure altitude with METAR QNH,
> assigning runways from OurAirports geometry **and abstaining when the margin is thin**, attaching a
> confidence and a `method_version` to every inference. A versioned calibration corpus supplies unimpeded
> reference times per `(airport, entry_sector)`, from which additional ASMA time, 15-minute intervals and
> weather-joined operational timelines follow in ClickHouse and dbt.
>
> **Validation is the product.** Event timing is compared against OPDI with the full eligible/detected/matched
> /unmatched population published, and the same detection re-run at 10 s, 25 s and 60 s to measure what
> sampling cadence costs. Daily arrival counts are compared against EUROCONTROL's published daily traffic on
> matching dates. Both are shown on a screen of their own, labelled with what they cannot prove. A read-only
> FastAPI serves three screens. Terraform manages every cloud resource. Recurring personal spend is €0,
> enforced structurally by the student subscription disabling rather than charging.

---

# First 10 Engineering Tasks **[REVISED v2.0]**

In strict dependency order. Each is startable with no further design decisions. Full detail, commands and
verification: **Day 1–2 of [`execution_plan_7days.md`](execution_plan_7days.md)**.

1. **Start the download of ONE Monday (2022-06-27) in the background**, then **`tar tvf` a file to verify the
   inner structure before writing any parser** (A7). Additional Mondays download only after the single-day
   path works end to end.
2. **Measure the eligible OPDI population** — `airops opdi-census` counting T14/T17 events at
   EHAM/EBBR/EDDL/EDDK. **This sets the Day-3 sample target before any results exist.** Highest-priority
   unknown in the project (A6).
3. **Freeze the contracts by hand:** `CanonicalObservation` (Pydantic), `CANONICAL_SCHEMA` (Arrow),
   `SourceAdapter`, `core/` signatures, ClickHouse DDL including `run_ledger`. Everything parallel depends on
   these, so you write them, not an agent.
4. **Repository skeleton.** `pyproject.toml`, ruff + mypy + pytest, pre-commit, CI, the **import-linter rule
   forbidding `airops/core/` from importing infrastructure**, and **`test_schema_parity`**.
5. **`docker compose up`**: ClickHouse only. Apply migrations from zero.
6. **`OpenSkySampleAdapter`.** Polars lazy scan with the **bbox filter pushed down during extraction** (never
   materialise the global frame), cast to `CANONICAL_SCHEMA`, Pydantic-validate a 1 000-row sample.
7. **Reference loaders.** OurAirports pinned by content hash, runway geometry parsed into threshold pairs,
   IEM METAR for the corpus dates. *(OSM polygons are not needed in V1.)*
8. **Idempotent ClickHouse loader** via `insert_arrow`, writing `run_ledger`. Prove it: two runs of one
   partition yield identical row counts.
9. **Vectorised sessionisation** (§28.2) with `leg_id = UUIDv5(icao24 ‖ first_seen_ms)`, plus `inspect-leg`
   showing raw → dedup → filter → leg → trajectory with provenance at each step.
10. **Live collector, in parallel.** OAuth2 with proactive refresh, WAL spool with `len|crc32|payload` framing
    and fsync-per-poll, `kill -9` recovery test. **Start it on Day 2** — off the critical path, but starting
    early yields ~5 days of live evidence by Day 7.

After task 10, event inference and Tier A validation begin (Day 3) — **the project's critical milestone**.

---

# What Not to Build Yet

| Deferred | Until |
|---|---|
| **Any ML model** | Tier A passes — features must be validated before anything learns from them |
| **Kubernetes / AKS / Helm / Argo CD** | V1 is complete and measured (ADR-006) |
| **A second ADS-B source** | Single-source acquisition holds ≥ 99 % for 30 days |
| **Departures, taxi-out, stand inference** | Arrivals are validated end to end |
| **More than four airports** | Tier B passes at four |
| **EDDF / a second bounding box** | Credit headroom is measured, not assumed |
| **Go-around as a published metric** | A statistically meaningful sample exists (months) |
| **UI polish, theming, mobile** | Every V1 screen shows correct data |
| **Alerting to email/Slack/push** | The detector's Tier C correlation is established |
| **Multi-region, HA, replicas** | Never for V1 — it would be theatre at this scale |
| **A public deployment** | Never — OpenSky's non-commercial terms and the absence of any SLA make it inappropriate |

---

# Definition of V1 Success

AirOps is legitimately complete and portfolio-ready when every condition in §71 is met — and, stated as the
one sentence that matters **[REVISED v2.0]**:

> **The system ingests real OpenSky state-vector archives and live OpenSky observations through a single
> canonical model, proven equivalent by test; it reconstructs flight events whose timing agrees with OPDI's
> independent implementation to a median of ≤ 30 s and a 95th percentile of ≤ 120 s — across ≥ 1 000 matched
> touchdowns at ≥ 3 airports, or ≥ 80 % of the eligible population measured beforehand, with that full
> population published; its detected arrival counts fall within 0.85–1.05 of EUROCONTROL's published daily
> traffic on the same dates; it quantifies how detection accuracy degrades from 10 s to 60 s sampling; it
> computes additional ASMA time from a versioned calibration corpus with sample counts published; every number
> published anywhere is measured rather than estimated; the whole thing runs on infrastructure created
> entirely by Terraform at €0 recurring personal cost — and its author can explain every subsystem without AI
> assistance.**

Note what this sentence no longer contains: **no duration**. v1.0's version led with "≥ 60 consecutive days",
which measured patience rather than engineering. Every clause above is a property of the *system*, verifiable
the moment it is true.

If the validation thresholds are not met, **V1 is not complete — and the response is to improve the algorithms
or to publish the achieved figures honestly with the claim lowered accordingly. It is never to lower the
threshold.**

---

## Appendix A — Diagram index

| Diagram | Section |
|---|---|
| System context and high-level architecture | §18 |
| End-to-end data flow | §20 |
| Real-time acquisition and the G1 gate | §21.2 |
| Entity relationships | §24.2 |
| Trajectory reconstruction pipeline | §29.1 |
| Flight lifecycle state machine | §30.1 |
| Burst cloud/network topology | §43 |
| Algorithm-change reprocessing flow | §50.4 |
| Testing pyramid | §52 |

## Appendix B — Glossary

**ADS-B** — Automatic Dependent Surveillance–Broadcast; position broadcast on 1090 MHz.
**AAL** — above aerodrome level. **ASMA** — Arrival Sequencing and Metering Area, a 40 NM radius cylinder.
**ATFM** — Air Traffic Flow Management. **Additional ASMA time** — observed ASMA transit minus an unimpeded
reference. **APDF** — Airport Operator Data Flow, EUROCONTROL's authoritative airport data submission.
**icao24** — 24-bit transponder address identifying an airframe. **Leg** — one synthesised flight session
(§28). **METAR/TAF** — routine observation / terminal forecast. **NM** — nautical mile (1 852 m).
**OPDI** — Open Performance Data Initiative. **QNH** — altimeter setting giving elevation above mean sea
level. **Regulation** — an ATFM measure capping flow. **State vector** — one aircraft's position and
kinematics at an instant. **Wake category** — L/M/H/J separation class.
