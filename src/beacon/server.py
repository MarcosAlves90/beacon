#!/usr/bin/env python3
"""Beacon public facade, CLI entrypoint and compatibility exports."""

from __future__ import annotations

import argparse
import asyncio
import os
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from aiohttp import web

from . import repository
from .app import create_app
from .budget import monthly_budget as _monthly_budget
from .context import SETTINGS_REF_KEY as _SETTINGS_REF_KEY
from .dashboard import _call_json, _percentile
from .proxy import _SSEUsageTracker, _recorded_stream_status
from .settings import (
    Settings,
    _apply_runtime_overrides,
    _environment_runtime_settings,
    _load_settings,
    _parse_limit,
    _serialize_runtime_override,
)

__all__ = [
    "Settings",
    "create_app",
    "main",
]


async def _main_server(settings: Settings) -> None:
    app = create_app(settings)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, settings.host, settings.port)
    await site.start()
    print(f"Beacon listening on http://{settings.host}:{settings.port}", flush=True)
    if not settings.no_ui:
        print(f"Dashboard: http://{settings.host}:{settings.port}/", flush=True)
    print(f"Upstream: {settings.upstream_url}", flush=True)
    print("Press Ctrl+C to stop.\n", flush=True)
    try:
        await asyncio.Event().wait()
    except (KeyboardInterrupt, asyncio.CancelledError):
        print("\nStopping...", flush=True)
    finally:
        await runner.cleanup()


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="beacon",
        description="Beacon local control plane for compatible agentic APIs.",
    )
    parser.add_argument(
        "--no-ui",
        action="store_true",
        help="Disable the web dashboard and emit JSON logs to stdout.",
    )
    subparsers = parser.add_subparsers(dest="command")
    export_parser = subparsers.add_parser("export", help="Create a consistent online SQLite backup.")
    export_parser.add_argument("path", nargs="?", default="beacon-export.db")
    import_parser = subparsers.add_parser("import", help="Replace Beacon data from a validated SQLite backup.")
    import_parser.add_argument("path")
    cleanup_parser = subparsers.add_parser("cleanup", help="Delete calls older than the retention period.")
    cleanup_parser.add_argument("--days", type=int, default=None)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.command == "export":
        repository.init()
        destination = repository.backup_to(Path(args.path))
        print(destination)
        return 0
    if args.command == "import":
        repository.replace_from(Path(args.path))
        print("Beacon data imported.")
        return 0
    if args.command == "cleanup":
        days = args.days if args.days is not None else _parse_limit(os.getenv("BEACON_RETENTION_DAYS"), 90)
        if days is None or days < 0:
            raise SystemExit("Retention days must be non-negative")
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        print(repository.delete_calls_before(cutoff))
        return 0
    settings = _load_settings(no_ui=args.no_ui)
    asyncio.run(_main_server(settings))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
