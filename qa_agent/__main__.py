r"""CLI entry point: `uv run python -m qa_agent [--cycles N] [--out PATH] [--url URL]`.

Connects to the already-running Unreal Editor's MCP server with the official
`mcp` SDK's Client, then hands the connection to qa_agent.loop.run().
"""

from __future__ import annotations

import asyncio
import sys

from mcp import Client

from qa_agent.cli import parse_args, resolve_out_path
from qa_agent.loop import run


async def main_async(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    out_path = resolve_out_path(args)
    print(f"Connecting to {args.url} ...")
    async with Client(args.url) as client:
        doc = await run(client, cycles=args.cycles, out_path=out_path)

    totals = doc["totals"]
    print(f"\nReport written to {out_path}")
    print(f"Run: level={doc['run']['level']} cycles_completed={doc['run']['cycles_completed']}/{doc['run']['cycles_planned']} aborted={doc['run']['aborted']}")
    print(f"Findings: {totals['unique_findings']} unique ({totals['total_occurrences']} occurrences)")
    for error_type, count in totals["by_error_type"].items():
        print(f"  {error_type}: {count}")
    return 1 if doc["run"]["aborted"] else 0


def main(argv: list[str] | None = None) -> int:
    return asyncio.run(main_async(argv))


if __name__ == "__main__":
    sys.exit(main())
