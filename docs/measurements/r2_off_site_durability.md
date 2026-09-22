# Real off-site durability — measured against Cloudflare R2

ADR-036. Everything below was executed against the live OpenSky feed and a real
private R2 bucket. Reproduce with `pytest tests/integration -m r2 -q` once the
`AIROPS_S3_*` variables are set; the suite skips with a named reason without
them.

## Connectivity

| Check | Result |
|---|---|
| `head_bucket` on the private bucket | OK — credentials valid, bucket reachable |
| Write → read round trip | identical, 26 B |
| `head_object` ContentLength | 26 |
| Probe object removed afterwards | 0 left under the probe prefix |

## The uploader reached a real provider unchanged

No code was modified to make this work — only configuration. That is the point
of the provider-neutral boundary, and it is the cheapest possible evidence that
the boundary is real.

| Step | Result |
|---|---|
| Live sample collected | 4 polls, 4 successes, **669 state vectors** |
| Sealed | 1 segment, 87,733 B, 4 records |
| Uploaded | 1 segment, 87,733 B, 0 failures |
| Object key | `raw/opensky/states/dt=2026-09-22/hour=20/seg-000000-cdc24615.frames` |
| **Second uploader run** | **0 uploaded**, still 1 object in the bucket |
| Downloaded bytes identical to local | **yes** |
| SHA-256 matches the checkpoint record | **yes** |
| Frames re-verified after the round trip | **4 records, 87,733/87,733 B consumed** |
| First record readable | `time=1790108127`, 168 states |

The frame-level re-verification matters more than the byte comparison. A durable
copy that cannot be decoded is not a backup, and the format's whole claim is
that every record carries its own checksum — that property has to survive the
network, not just the disk.

## Recovery when the local copy is gone

Performed in this order deliberately: **confirm the remote copy is identical
before touching anything local**, and move the local file aside rather than
deleting it. A test that destroys the only copy to prove a backup works is the
wrong shape of experiment.

| Step | Result |
|---|---|
| 1. Remote size / SHA-256 vs checkpoint | 87,733 B, matches |
| 1. Remote bytes vs local bytes | identical → safe to proceed |
| 2. Local segment moved aside | `segment.exists() == False`, preserved copy intact |
| 3. Restored from R2 | 87,733 B, byte-identical |
| 3. Sealed after restore (marker + size agree) | **yes** |
| 3. Frames verified | 4 records, 87,733/87,733 B consumed |
| 3. First / last record | `time=1790108127` (168 states) / `time=1790108157` (166 states) |
| 4. Preserved copy still present | yes, 87,733 B |

## Credential separation, verified by attempting the forbidden

The collector's token is scoped to object read/write on one bucket. Rather than
trusting that, the suite *attempts* bucket-management calls and requires each to
fail:

| Call | Result |
|---|---|
| `get_bucket_versioning` | `AccessDenied` |
| `get_bucket_lifecycle_configuration` | `AccessDenied` |
| `get_bucket_tagging` | `AccessDenied` |
| `get_bucket_encryption` | `AccessDenied` |
| `list_buckets` | `AccessDenied` |
| `get_public_access_block` | `NotImplemented` — R2 lacks this API entirely |

A token scoped too widely behaves identically in normal operation and only shows
up the day something goes wrong.

## Storage used

| | |
|---|---|
| Objects in bucket | 1 |
| Bytes stored | 87,733 (0.08 MiB) |
| Free tier | 10 GiB |

**No cost has been observed.** The free tier covers this comfortably, but a
billing period has not completed and DoD 14 wants a measured cost export, not an
inference from a pricing page.

---

# What this does NOT prove

- **Not production HA.** One bucket, one region, one account. No failover, no
  cross-region replication that this project verified, no restore drill beyond a
  single segment, and no monitoring of whether the remote copy is still there
  tomorrow. R2 replicates within its own infrastructure; none of that was
  measured here and none of it is claimed.
- **Not Terraform-managed.** The bucket was created by hand. The existing module
  cannot target R2 — `get_public_access_block` is `NotImplemented` and the
  module requires versioning that could not be verified without an admin
  credential. See ADR-036.
- **No destroy path.** DoD 14 wants "destroy leaves nothing billable". Nothing
  has been destroyed, because nothing was provisioned by code.
- **Not continuous.** One segment, uploaded once, by hand. The collector does
  not yet upload on a schedule; `airops collect-live` spools, and uploading is a
  separate step somebody runs.
- **LocalStack still does the work in CI.** These tests skip without
  credentials, so the only object-store behaviour CI verifies is the emulator's.

## G6

Real off-site durability now exists — the value G6 was protecting. The criterion
as written is still not met: not Terraform-managed, no destroy exercised, no
cost measured. **G6 stays partial**, with a reason that is now specific rather
than "there is no cloud account".
