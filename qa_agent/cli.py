r"""Pure argument handling — no editor connection, no asyncio, so it is
testable with plain argv lists (see tests/test_cli.py)."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_URL = "http://127.0.0.1:8000/mcp"
DEFAULT_CYCLES = 15


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="qa_agent",
        description="Adversarial QA agent for Golden Hour's L_VRPawnValidation — drives the "
        "running Unreal Editor over its MCP bridge and tries to break the game.",
    )
    parser.add_argument(
        "--cycles", type=int, default=DEFAULT_CYCLES, help=f"Number of behavior cycles to run (default: {DEFAULT_CYCLES})"
    )
    parser.add_argument(
        "--out", type=str, default=None, help="Report output path (default: reports/run-<UTC timestamp>.json)"
    )
    parser.add_argument("--url", type=str, default=DEFAULT_URL, help=f"Unreal Editor MCP server URL (default: {DEFAULT_URL})")
    return parser


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    return build_parser().parse_args(argv)


def default_out_path(now: datetime | None = None) -> Path:
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%d-%H%M%S")
    return Path("reports") / f"run-{stamp}.json"


def resolve_out_path(args: argparse.Namespace) -> Path:
    return Path(args.out) if args.out else default_out_path()
