"""CLI entrypoint running the stdio MCP callback server."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence

from call_callback.core.config import load_config
from call_callback.core.paths import resolve_paths
from call_callback.server.mcp_tools import create_mcp_server


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="call-callback",
        description="Lightweight stdio MCP callback bridge for external agents.",
    )
    parser.add_argument("--config-dir", default=None, help="Override config directory")
    parser.add_argument("--log-dir", default=None, help="Override temp log directory")

    subparsers = parser.add_subparsers(dest="command")
    subparsers.add_parser("stdio", help="Serve the `chat` MCP tool over stdio (default)")
    subparsers.add_parser("paths", help="Print resolved config and daily log paths")
    return parser


def main(argv: Sequence[str] | None = None) -> None:
    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    command = args.command or "stdio"

    paths = resolve_paths(config_dir=args.config_dir, log_dir=args.log_dir)
    config = load_config(paths, initialize_missing=True)

    if command == "paths":
        payload = {
            "config_dir": str(paths.config_dir),
            "config_file": str(paths.config_file),
            "log_dir": str(paths.log_dir),
            "today_log_file": str(paths.log_file_for()),
            "relay_url": config.relay.url,
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return

    if command == "stdio":
        mcp = create_mcp_server(paths, config)
        mcp.run(transport="stdio")
        return

    parser.print_help(sys.stderr)
    sys.exit(2)
