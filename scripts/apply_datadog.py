"""Push the dashboard and monitors in `infrastructure/datadog/` to the backend.

**Why a script and not Terraform.** The repository already runs Terraform for
object storage, so the provider would fit the idiom — but it would bring a
second state file for four monitors and one dashboard, and state is the part of
Terraform that costs something to own. This is idempotent without state: every
object is matched by its name, updated when it exists and created when it does
not, so running it twice is the same as running it once. If the Datadog surface
ever grows past a handful of objects, that trade flips.

**No credentials live here.** Both keys are read from the environment, and
neither is printed, logged or echoed back — not even truncated. The API key
alone is not enough: creating dashboards and monitors needs an *Application*
key as well, which is a separate thing the operator creates once.

**Nothing in `airops/` or `services/` imports this.** It is operational tooling
that happens to be written in Python, like `verify_archive.py`, and it sits on
the same side of the boundary as `docker-compose.yml`: the application speaks
OTLP and stops, and which backend consumes that is configuration.

    DD_API_KEY=… DD_APP_KEY=… python scripts/apply_datadog.py
    python scripts/apply_datadog.py --dry-run     # no keys needed
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from airops import env  # noqa: E402  -- after sys.path, so this runs uninstalled

DEFINITIONS = ROOT / "infrastructure" / "datadog"
DEFAULT_SITE = "us5.datadoghq.com"

# Monitor messages carry this placeholder rather than a handle. A notification
# target is a property of whoever is on call, not of the repository, and
# hard-coding one would either leak an address or silently page nobody.
NOTIFY_PLACEHOLDER = "@AIROPS_NOTIFY"


def _headers() -> dict[str, str]:
    api_key = os.environ.get("DD_API_KEY", "")
    app_key = os.environ.get("DD_APP_KEY", "")
    missing = [n for n, v in (("DD_API_KEY", api_key), ("DD_APP_KEY", app_key)) if not v]
    if missing:
        # Names, never values. The same rule airops.env follows.
        raise SystemExit(
            f"missing {', '.join(missing)} in the environment.\n"
            "DD_API_KEY is the ingest key the agent already uses; DD_APP_KEY is a separate "
            "Application Key, created once under Organization Settings > Application Keys.\n"
            "Put both in .env (gitignored) or export them. Re-run with --dry-run to check the "
            "definitions without either."
        )
    return {
        "Content-Type": "application/json",
        "DD-API-KEY": api_key,
        "DD-APPLICATION-KEY": app_key,
    }


def resolve_notification(body: dict[str, Any]) -> dict[str, Any]:
    """Substitute the notification handle, or remove the block entirely.

    Leaving `@AIROPS_NOTIFY` in place would create a monitor that tries to
    notify a handle nobody owns — an alert that fires into the void is worse
    than one that is honestly in-app only, because it looks configured.
    """
    target = os.environ.get("AIROPS_DD_NOTIFY", "").strip()
    message = body.get("message", "")
    if NOTIFY_PLACEHOLDER not in message:
        return body

    if target:
        body["message"] = message.replace(NOTIFY_PLACEHOLDER, target)
    else:
        head, _, _ = message.partition("\n\n{{#is_alert}}")
        body["message"] = head
    return body


def load(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def monitors() -> list[tuple[Path, dict[str, Any]]]:
    return [
        (p, resolve_notification(load(p)))
        for p in sorted((DEFINITIONS / "monitors").glob("*.json"))
    ]


def dashboards() -> list[tuple[Path, dict[str, Any]]]:
    return [(p, load(p)) for p in sorted(DEFINITIONS.glob("dashboard-*.json"))]


class Datadog:
    def __init__(self, site: str) -> None:
        self.base = f"https://api.{site}/api/v1"
        self.client = httpx.Client(headers=_headers(), timeout=30.0)

    def _json(self, response: httpx.Response) -> Any:
        if response.status_code >= 400:
            # The body says what is wrong (a bad query, a metric that does not
            # exist yet); the request headers carry the keys and are not shown.
            raise SystemExit(f"{response.status_code} from Datadog: {response.text[:500]}")
        return response.json()

    def existing_monitors(self) -> dict[str, int]:
        found = self._json(self.client.get(f"{self.base}/monitor"))
        return {m["name"]: m["id"] for m in found}

    def existing_dashboards(self) -> dict[str, str]:
        found = self._json(self.client.get(f"{self.base}/dashboard"))
        return {d["title"]: d["id"] for d in found.get("dashboards", [])}

    def apply_monitor(self, body: dict[str, Any], existing: dict[str, int]) -> str:
        name = body["name"]
        if name in existing:
            self._json(self.client.put(f"{self.base}/monitor/{existing[name]}", json=body))
            return f"updated  monitor   {name}  (id {existing[name]})"
        created = self._json(self.client.post(f"{self.base}/monitor", json=body))
        return f"created  monitor   {name}  (id {created['id']})"

    def apply_dashboard(self, body: dict[str, Any], existing: dict[str, str]) -> str:
        title = body["title"]
        if title in existing:
            self._json(self.client.put(f"{self.base}/dashboard/{existing[title]}", json=body))
            return f"updated  dashboard {title}  (id {existing[title]})"
        created = self._json(self.client.post(f"{self.base}/dashboard", json=body))
        return f"created  dashboard {title}  (id {created['id']})"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="print what would be sent, and to where, without credentials or a request",
    )
    parser.add_argument("--site", default=os.environ.get("DD_SITE", DEFAULT_SITE))
    args = parser.parse_args(argv)

    # The same loader the CLI uses. Without this the documented workflow -- put
    # both keys in .env -- silently would not work, and the script would report
    # them missing while they sat in the file it told you to put them in. The
    # real environment still wins, so CI and a shell export are unaffected.
    env.load()

    to_apply = dashboards() + monitors()
    if not to_apply:
        raise SystemExit(f"no definitions found under {DEFINITIONS}")

    if args.dry_run:
        target = os.environ.get("AIROPS_DD_NOTIFY", "").strip()
        print(f"site:         api.{args.site}")
        print(f"notification: {target or 'none set -- monitors will be in-app only'}")
        for path, body in to_apply:
            kind = "dashboard" if "title" in body else "monitor"
            print(f"  would apply {kind:<9} {body.get('title') or body['name']}  <- {path.name}")
        return 0

    api = Datadog(args.site)
    monitor_ids = api.existing_monitors()
    dashboard_ids = api.existing_dashboards()

    for _path, body in to_apply:
        if "title" in body:
            print(api.apply_dashboard(body, dashboard_ids))
        else:
            print(api.apply_monitor(body, monitor_ids))
    return 0


if __name__ == "__main__":
    sys.exit(main())
