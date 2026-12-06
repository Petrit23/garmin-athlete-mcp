"""Command line: run the server, save your key, sync history."""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
from datetime import date, timedelta

from garmin_personal_api.constants import DEFAULT_API_KEY_FILE

from . import config


def _save_key(key: str) -> str:
    path = DEFAULT_API_KEY_FILE.expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(key.strip() + "\n")
    return str(path)


def cmd_auth(args: argparse.Namespace) -> int:
    print("Create a Personal API key at https://connect.garmin.com/app/settings/personalApiToken")
    key = getpass.getpass("Paste your Garmin Personal API key (hidden): ").strip()
    if not key:
        print("No key entered.", file=sys.stderr)
        return 1
    path = _save_key(key)
    from .api import GarminApi
    try:
        GarminApi(key).client()
    except Exception as exc:  # noqa: BLE001
        print(f"Saved to {path}, but Garmin rejected it: {exc}", file=sys.stderr)
        return 1
    print(f"Key works. Saved to {path} (readable only by you).")
    return 0


def cmd_sync(args: argparse.Namespace) -> int:
    from .api import GarminApi
    from .archive import Archive
    api = GarminApi()
    archive = Archive(config.archive_path(), api)
    end = date.today()
    start = end - timedelta(days=args.days - 1)
    for kind in ("hrv", "sleep", "summary", "vo2max"):
        archive.ensure_daily(kind, start, end)
        print(f"  {kind}: done", file=sys.stderr)
    archive.ensure_activities(start, end)
    print(json.dumps(archive.stats(), indent=2))
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    from .archive import Archive
    from .plan import load_plan
    plan = load_plan(config.plan_path())
    print(json.dumps({
        "archive": str(config.archive_path()),
        "contents": Archive(config.archive_path()).stats(),
        "plan": plan.source or f"none (expected at {config.plan_path()})",
        "key_file": str(DEFAULT_API_KEY_FILE.expanduser()),
        "key_present": DEFAULT_API_KEY_FILE.expanduser().exists() or bool(os.environ.get("GARMIN_PERSONAL_API_KEY")),
    }, indent=2))
    return 0


def cmd_plan_template(args: argparse.Namespace) -> int:
    from .plan import EXAMPLE
    print(EXAMPLE)
    return 0


def _demo_server():
    from .api import GarminApi
    from .demo import FakeClient, demo_plan
    if args.tools:
        os.environ["GARMIN_ATHLETE_TOOLS"] = args.tools
    from .server import build_server
    scenario = os.environ.get("GARMIN_ATHLETE_DEMO_SCENARIO", "normal")
    demo_dir = config.data_dir() / "demo" / scenario
    demo_dir.mkdir(parents=True, exist_ok=True)
    os.environ["GARMIN_ATHLETE_DATA_DIR"] = str(demo_dir)  # keep demo data out of the real archive
    if "GARMIN_ATHLETE_PLAN" not in os.environ:
        plan = demo_dir / "plan.toml"
        plan.write_text(demo_plan(date.today()))
        os.environ["GARMIN_ATHLETE_PLAN"] = str(plan)
    kwargs = {"bad_night": {"last_night_hrv": 42, "last_rhr": 53}}.get(scenario, {})
    return build_server(GarminApi(client=FakeClient(today=date.today(), **kwargs)))


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="garmin-athlete-mcp", description=__doc__)
    p.add_argument("--http", action="store_true", help="serve streamable HTTP instead of stdio")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8492)
    p.add_argument("--demo", action="store_true", help="serve realistic sample data (no Garmin key needed)")
    p.add_argument("--tools", help='which tools to serve: "all" (default), "analysis", or a comma-separated list')
    sub = p.add_subparsers(dest="command")
    sub.add_parser("serve", help="run the MCP server (default)")
    sub.add_parser("auth", help="save and test your Garmin Personal API key")
    s = sub.add_parser("sync", help="download history into the local archive")
    s.add_argument("--days", type=int, default=90)
    sub.add_parser("status", help="show archive, plan and key status")
    sub.add_parser("plan-template", help="print an example plan.toml")
    args = p.parse_args(argv)

    if args.command == "auth":
        return cmd_auth(args)
    if args.command == "sync":
        return cmd_sync(args)
    if args.command == "status":
        return cmd_status(args)
    if args.command == "plan-template":
        return cmd_plan_template(args)

    from .server import build_server
    if args.demo:
        server = _demo_server()
    else:
        server = build_server()
    if args.http:
        if args.host not in ("127.0.0.1", "localhost", "::1"):
            print("Warning: no authentication on HTTP mode. Only expose it behind a VPN or authenticating proxy.",
                  file=sys.stderr)
        server.run("streamable-http", host=args.host, port=args.port)
    else:
        server.run("stdio")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
