"""CLI entrypoint running the stdio MCP callback server."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections.abc import Sequence
from importlib.metadata import PackageNotFoundError, version
from typing import Any

import httpx

from call_callback.core.config import AppConfig, load_config
from call_callback.core.paths import AppPaths, resolve_paths
from call_callback.relay.client import DEFAULT_SIDECAR_TOKEN_PATH, RelayClient, RelayError
from call_callback.server.mcp_tools import create_mcp_server


def _package_version() -> str:
    try:
        return version("Call-Callback")
    except PackageNotFoundError:
        return "0.1.1"


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="call-callback",
        description=(
            "Lightweight stdio MCP callback bridge for Servant agents to message a "
            "Master Antigravity session."
        ),
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {_package_version()}")
    parser.add_argument("--config-dir", default=None, help="Override config directory")
    parser.add_argument("--log-dir", default=None, help="Override temp log directory")

    subparsers = parser.add_subparsers(dest="command")
    subparsers.add_parser(
        "stdio",
        help="Serve `list_conversations` and `chat` MCP tools over stdio (default)",
    )
    paths_parser = subparsers.add_parser("paths", help="Print resolved config and daily log paths")
    paths_parser.add_argument(
        "--no-init",
        action="store_true",
        help="Inspect paths without creating a missing config.yaml",
    )
    subparsers.add_parser("doctor", help="Check external-relay health, auth, and connectivity")
    return parser


async def _run_doctor(paths: AppPaths, config: AppConfig) -> tuple[dict[str, Any], int]:
    report: dict[str, Any] = {
        "relay_url": config.relay.url,
        "config_file": str(paths.config_file),
        "health_ok": False,
        "conversations_ok": False,
        "auth_required": None,
        "conversation_count": 0,
        "error": "",
    }
    async with RelayClient(config.relay) as relay:
        try:
            health_resp = await relay._raw_request("GET", "/health")
            report["health_status"] = health_resp.status_code
            if health_resp.status_code == 200:
                health_data = health_resp.json()
                report["health_ok"] = health_data.get("status") == "ok"
                report["auth_required"] = health_data.get("authRequired")
                report["ls_configured"] = health_data.get("lsAddressConfigured")
                report["csrf_configured"] = health_data.get("csrfConfigured")
        except (httpx.HTTPError, ValueError) as exc:
            report["error"] = f"/health check failed: {exc}"
            return report, 1

        try:
            conversations = await relay.list_conversations(page_size=5)
            report["conversations_ok"] = True
            report["conversation_count"] = len(conversations)
        except RelayError as exc:
            report["error"] = str(exc)
            return report, 1

    return report, 0 if report["health_ok"] and report["conversations_ok"] else 1


def main(argv: Sequence[str] | None = None) -> None:
    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    command = args.command or "stdio"

    paths = resolve_paths(config_dir=args.config_dir, log_dir=args.log_dir)
    initialize_missing = not (command == "paths" and getattr(args, "no_init", False))
    try:
        config = load_config(paths, initialize_missing=initialize_missing)
    except Exception as exc:
        print(f"Configuration error in {paths.config_file}: {exc}", file=sys.stderr)
        sys.exit(2)

    if command == "paths":
        payload = {
            "config_dir": str(paths.config_dir),
            "config_file": str(paths.config_file),
            "config_exists": paths.config_file.exists(),
            "log_dir": str(paths.log_dir),
            "today_log_file": str(paths.log_file_for()),
            "default_sidecar_token_file": str(DEFAULT_SIDECAR_TOKEN_PATH),
            "relay_url": config.relay.url,
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return

    if command == "doctor":
        report, exit_code = asyncio.run(_run_doctor(paths, config))
        print(json.dumps(report, ensure_ascii=False, indent=2))
        if exit_code != 0:
            sys.exit(exit_code)
        return

    if command == "stdio":
        mcp = create_mcp_server(paths, config)
        mcp.run(transport="stdio")
        return

    parser.print_help(sys.stderr)
    sys.exit(2)
