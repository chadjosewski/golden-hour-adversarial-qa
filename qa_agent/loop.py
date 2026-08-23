r"""The QA loop: START -> N behavior cycles -> END, fail-closed reporting.

`run()` takes a `ToolCaller` (an already-connected `mcp.Client`, or a fake
one in tests — see bridge.ToolCaller) and drives the whole run. It never
lets an exception escape without first flushing whatever findings were
collected so far: a crash mid-run still produces the best report available,
per the assignment's "write the report even on crash/abort" requirement.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from qa_agent.behaviors import PROBES, discover_context, log_scan_findings, short_name
from qa_agent.bridge import EditorBridge, ToolCaller
from qa_agent.findings import Finding
from qa_agent.report import ReportWriter, RunHeader

Console = Callable[[str], None]


async def run(
    caller: ToolCaller,
    cycles: int,
    out_path: Path | str,
    console: Console = print,
) -> dict:
    bridge = EditorBridge(caller)
    header = RunHeader(level="<unknown>", cycles_planned=cycles)
    writer = ReportWriter(header, out_path)

    try:
        # SceneTools.get_current_level() reports the level-editor tab's
        # level, which reads back as an empty string while PIE is active
        # (confirmed live, 2026-08-23 — an editor-API quirk, not something
        # this agent controls) — so the level name is read BEFORE starting
        # PIE, while the editor still reports it normally.
        level = await bridge.get_current_level()
        header.level = level

        console("Starting PIE...")
        running = await bridge.start_pie(warmup_seconds=2.0)
        if not running:
            header.aborted = True
            header.abort_reason = "StartPIE did not result in a running PIE session (re-probed IsPIERunning)"
            console("ABORT: PIE did not start. See the safety-rule note in README before retrying.")
            return writer.flush()

        bridge.reset_log_window()
        ctx = await discover_context(bridge, level)
        console(
            f"PIE running. level={level} pawn={short_name(ctx.pawn_ref)} "
            f"casualty={short_name(ctx.gavin_ref)} tourniquet={short_name(ctx.tourniquet_ref)}"
        )

        for cycle in range(cycles):
            probe = PROBES[cycle % len(PROBES)]
            console(f"[cycle {cycle + 1}/{cycles}] {probe.__name__}")
            try:
                cycle_findings = await probe(bridge, ctx, cycle)
            except Exception as exc:  # a probe itself crashing is evidence, not a run-ender
                cycle_findings = [
                    Finding(
                        location={"level": level, "actor": None, "component": probe.__name__},
                        error_type="runtime_script_error",
                        game_context={"behavior": probe.__name__, "cycle": cycle, "exception": type(exc).__name__},
                        evidence=f"probe raised {type(exc).__name__}: {exc}",
                        severity="high",
                    )
                ]
                console(f"    probe raised {exc!r} — logged as a finding, continuing")

            try:
                cycle_findings += await log_scan_findings(bridge, ctx, cycle, probe.__name__)
            except Exception as exc:
                console(f"    log scan failed this cycle: {exc!r} (continuing)")

            for f in cycle_findings:
                console(f"    FINDING [{f.error_type}] {f.evidence}")
                writer.add(f)

            header.cycles_completed = cycle + 1
            writer.flush()  # fail-closed: persist after every cycle, not only at the end

        header.ended_at = _now_iso()
        console("Run complete.")
    except Exception as exc:
        header.aborted = True
        header.abort_reason = f"{type(exc).__name__}: {exc}"
        header.ended_at = _now_iso()
        console(f"ABORT: {exc!r}")
    finally:
        try:
            await bridge.stop_pie()
        except Exception as exc:
            console(f"StopPIE failed during cleanup: {exc!r}")
        doc = writer.flush()

    return doc


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
