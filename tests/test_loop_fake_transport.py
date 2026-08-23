r"""End-to-end loop test against a FAKE MCP transport — no running editor, no
network. The fake reproduces the real game's tourniquet bug on purpose (its
"Y"/place handler is a deliberate no-op, exactly like the reported live
defect) so this test proves the whole pipeline — bridge -> behaviors ->
detectors -> findings -> report — actually surfaces an interaction_no_effect
finding for the place step, end to end, offline.
"""

from __future__ import annotations

import asyncio
import json

import qa_agent.behaviors as behaviors
from qa_agent.loop import run

TOURNIQUET_ORDER = ["Stowed", "PickedUp", "Placed", "Tightened", "Secured"]

SHALLOW_SNAPSHOT = 'window "Fake Unreal Editor" [focused] [pos=0,0 size=100,100] [ref=w1]\n'
DEEP_SNAPSHOT = SHALLOW_SNAPSHOT + "  splitter [pos=0,0 size=90,90] [ref=sp1]\n"


class FakeContentBlock:
    def __init__(self, text: str) -> None:
        self.text = text


class FakeToolResult:
    def __init__(self, return_value, is_error: bool = False, raw_text: str | None = None) -> None:
        self.is_error = is_error
        if raw_text is not None:
            text = raw_text
        else:
            text = json.dumps({"returnValue": return_value})
        self.content = [FakeContentBlock(text)]


class FakeGameState:
    def __init__(self) -> None:
        self.pie_running = False
        self.pawn_location = {"x": 0.0, "y": 0.0, "z": 90.0}
        self.gavin = {"bIsAlive": True, "painLevel01": 0.2, "consciousnessLevel01": 0.8}
        # This is deliberately the same enum name the real level reports for
        # its initial state (see behaviors.py module docstring).
        self.tourniquet_state = "Stowed"
        self.logs: list[str] = []


class FakeMCPCaller:
    """Implements the same surface EditorBridge expects from `mcp.Client`:
    an async call_tool(name, arguments) returning something with .is_error
    and .content[i].text. Only understands the one top-level tool the real
    server exposes for toolset dispatch: "call_tool"."""

    def __init__(self) -> None:
        self.game = FakeGameState()
        self.calls: list[tuple[str, str]] = []
        self.call_log: list[dict] = []

    async def call_tool(self, name: str, arguments: dict | None = None, **kwargs) -> FakeToolResult:
        assert name == "call_tool", f"unexpected top-level tool {name!r}"
        arguments = arguments or {}
        toolset = arguments["toolset_name"]
        tool = arguments["tool_name"]
        args = arguments.get("arguments", {})
        self.calls.append((toolset, tool))
        # Full per-call record (tool name + args) so tests can reconstruct the
        # exact ORDER of, e.g., set_actor_transform vs PressKey calls -- the
        # (toolset, tool) tuple alone can't prove a position reset actually
        # preceded a given key press.
        self.call_log.append({"tool": tool, "args": args})
        g = self.game

        if tool == "IsPIERunning":
            return FakeToolResult(g.pie_running)
        if tool == "StartPIE":
            g.pie_running = True
            g.logs.append("LogTemp: Display: fake PIE session started")
            return FakeToolResult(None)
        if tool == "StopPIE":
            g.pie_running = False
            return FakeToolResult(None)
        if tool == "get_current_level":
            return FakeToolResult("/Fake/Levels/L_Fake.L_Fake")
        if tool == "find_actors":
            return FakeToolResult(self._find_actors(args.get("name", "")))
        if tool == "get_actor_transform":
            ref = args["actor"]["refPath"]
            loc = dict(g.pawn_location) if "FakePawn" in ref else {"x": 800.0, "y": 0.0, "z": 90.0}
            return FakeToolResult({"location": loc, "rotation": {"pitch": 0, "yaw": 0, "roll": 0}, "scale": {"x": 1, "y": 1, "z": 1}})
        if tool == "set_actor_transform":
            ref = args["actor"]["refPath"]
            if "FakePawn" in ref:
                g.pawn_location = dict(args["xform"]["location"])
            return FakeToolResult(None)
        if tool == "get_properties":
            ref = args["instance"]["refPath"]
            props = args["properties"]
            source = self._property_source(ref)
            payload = {p: source.get(p) for p in props}
            return FakeToolResult(None, raw_text=json.dumps({"returnValue": json.dumps(payload)}))
        if tool == "set_properties":
            ref = args["instance"]["refPath"]
            values = json.loads(args["values"])
            if "Gavin" in ref:
                g.gavin.update(values)  # deliberately unclamped, like a naive real setter would be
            return FakeToolResult(True)
        if tool == "GetLogEntries":
            return FakeToolResult(list(g.logs))
        if tool == "Snapshot":
            return FakeToolResult(DEEP_SNAPSHOT if args.get("ref") else SHALLOW_SNAPSHOT)
        if tool == "Observe":
            return FakeToolResult("observer_1")
        if tool == "Click":
            return FakeToolResult(True)
        if tool == "Windows":
            return FakeToolResult("OK")
        if tool == "PressKey":
            self._apply_key(args["key"])
            return FakeToolResult(True)
        raise AssertionError(f"FakeMCPCaller: unhandled tool {toolset}.{tool}")

    def _find_actors(self, name_filter: str) -> list[dict]:
        mapping = {
            "goldenhourpawn": "/Fake/Levels/L_Fake.L_Fake:PersistentLevel.BP_FakePawn_C_0",
            "gavin": "/Fake/Levels/L_Fake.L_Fake:PersistentLevel.BP_Gavin_C_0",
            "tourniquet": "/Fake/Levels/L_Fake.L_Fake:PersistentLevel.BP_Tourniquet_C_0",
            "cube": "/Fake/Levels/L_Fake.L_Fake:PersistentLevel.Cube_0",
        }
        needle = name_filter.lower()
        for key, ref in mapping.items():
            if needle in key or key in needle:
                return [{"refPath": ref}]
        return []

    def _property_source(self, ref: str) -> dict:
        if "Gavin" in ref:
            return self.game.gavin
        if "Tourniquet" in ref:
            return {"state": self.game.tourniquet_state}
        return {}

    def _apply_key(self, key: str) -> None:
        g = self.game
        if key == "T" and g.tourniquet_state == "Stowed":
            g.tourniquet_state = "PickedUp"
        elif key == "Y":
            pass  # THE deliberately-reproduced bug: place never advances state
        elif key == "U" and g.tourniquet_state == "Placed":
            g.tourniquet_state = "Tightened"
        elif key == "I" and g.tourniquet_state == "Tightened":
            g.tourniquet_state = "Secured"
        # V / B / P / C / N / M / F10 / F9: intentionally no state mutation
        # in the fake (read-only diagnostics, matching real expected behavior).


def test_full_loop_surfaces_the_reproduced_placement_bug(monkeypatch, tmp_path):
    # Real movement probes sleep SETTLE_SECONDS twice each; the fake has no
    # gravity simulation to wait for, so collapse that to keep the test fast.
    monkeypatch.setattr(behaviors, "SETTLE_SECONDS", 0)
    monkeypatch.setattr(behaviors, "LOG_SETTLE_SECONDS", 0)

    caller = FakeMCPCaller()
    out_path = tmp_path / "run-fake.json"
    log_lines: list[str] = []

    doc = asyncio.run(run(caller, cycles=len(behaviors.PROBES), out_path=out_path, console=log_lines.append))

    assert out_path.exists()
    assert doc["run"]["aborted"] is False
    assert doc["run"]["cycles_completed"] == len(behaviors.PROBES)
    assert doc["run"]["level"] == "/Fake/Levels/L_Fake.L_Fake"

    place_findings = [f for f in doc["findings"] if f["error_type"] == "interaction_no_effect"]
    assert place_findings, "expected the reproduced tourniquet-placement bug to surface as a finding"
    assert any("place" in f["game_context"].get("step", "") for f in place_findings)

    # The pain/consciousness invariant probe writes unclamped hostile values
    # into the fake's naive setter, so that finding type should show up too —
    # proves the report legitimately carries more than one taxonomy entry.
    assert any(f["error_type"] == "invariant_violation" for f in doc["findings"])

    # PIE was started and stopped exactly once each (start/stop lifecycle,
    # not left running after the loop ends).
    start_calls = [c for c in caller.calls if c[1] == "StartPIE"]
    stop_calls = [c for c in caller.calls if c[1] == "StopPIE"]
    assert len(start_calls) == 1
    assert len(stop_calls) == 1
    assert caller.game.pie_running is False


def test_repeat_cycle_does_not_double_count_pickup_as_broken(monkeypatch, tmp_path):
    """Regression test: interaction_normal_sequence must not flag "pickup"
    as interaction_no_effect on a SECOND pass once the tourniquet is already
    past its pristine starting state (that press is a correct idempotent
    no-op, not a bug) — while still correctly re-flagging "place" every
    time it is exercised, since that one really is still broken."""
    monkeypatch.setattr(behaviors, "SETTLE_SECONDS", 0)
    monkeypatch.setattr(behaviors, "LOG_SETTLE_SECONDS", 0)
    caller = FakeMCPCaller()
    out_path = tmp_path / "run-fake-repeat.json"

    # Run interaction_normal_sequence's cycle index (3) twice: once at
    # cycle 3, once again at cycle 3 + len(PROBES).
    cycles = len(behaviors.PROBES) + 4
    doc = asyncio.run(run(caller, cycles=cycles, out_path=out_path, console=lambda _msg: None))

    assert doc["run"]["cycles_completed"] == cycles
    no_effect = [f for f in doc["findings"] if f["error_type"] == "interaction_no_effect"]
    steps_seen = {f["game_context"].get("step") for f in no_effect}
    assert steps_seen == {"place"}, f"expected only 'place' to be flagged, got {steps_seen}"
    place_finding = next(f for f in no_effect if f["game_context"]["step"] == "place")
    assert place_finding["occurrences"] == 2, "place is broken on both passes and should dedupe with occurrences=2"


def test_loop_flushes_a_report_even_when_pie_never_starts(tmp_path):
    class NeverStartsCaller(FakeMCPCaller):
        async def call_tool(self, name, arguments=None, **kwargs):
            arguments = arguments or {}
            if arguments.get("tool_name") == "StartPIE":
                return FakeToolResult(None)  # call "succeeds" but IsPIERunning will still say False
            return await super().call_tool(name, arguments, **kwargs)

    out_path = tmp_path / "run-abort.json"
    doc = asyncio.run(run(NeverStartsCaller(), cycles=5, out_path=out_path, console=lambda _msg: None))

    assert out_path.exists()
    assert doc["run"]["aborted"] is True
    assert doc["run"]["cycles_completed"] == 0
    assert doc["findings"] == []
