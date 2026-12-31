# Disposable R2 infrastructure check

**Status: prepared offline.** The local replay never needs this test. Run it only with explicit approval for the target account. The commands below do not import or manage the raw bucket.

## Offline checks

```bash
bash scripts/check-r2-probe.sh
bash tests/offline-probe.sh
```

The second command replaces Terraform with a Bash function, checks the call order, simulates drift and a failed apply, and verifies the cleanup attempt. It provides no evidence of cloud deployment or cost.

## Live procedure for a future authorised run

1. Review [ADR-040](../adr/ADR-040-terraform-over-real-r2.md) and the [probe root](../../infrastructure/environments/r2-probe/). Use Bash, Python 3 and Terraform 1.9 or later. Keep shell tracing off.
2. In an isolated shell, supply `CLOUDFLARE_ACCOUNT_ID` and a scoped `CLOUDFLARE_API_TOKEN` through a secret manager. The wrapper does not source files or accept credentials as arguments. Review permissions and potential charges first.
3. Only with approval, run `bash scripts/check-r2-probe.sh --run-disposable-probe`. Record the generated name and private work directory. Terraform uses a fresh local state and the checked-in provider lock. The probe remains empty.
4. Require a successful apply, a second plan with exit 0, a successful destroy and an empty state. Check the exact probe name independently in the provider dashboard. If interrupted or cleanup fails, retain the printed directory and reconcile **only the generated probe** with the provider. An empty state alone cannot rule out an orphan.
5. Keep credentials, local state and plans private. Archive a redacted run summary and a provider billing export for the relevant period. Verify absence of ongoing spend independently. Never treat the simulated test or a storage reading as a bill.

The existing raw zone has separate state. Its import and no-change plan need a separate review and permission. Keep lifecycle management disabled and never apply a replacement plan. G6 remains open.
