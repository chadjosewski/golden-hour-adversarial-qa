r"""EditorBridge — the one place that knows how to drive the Unreal Editor's
Model Context Protocol server.

Every call this agent makes to the editor goes through the server's
meta-tool `call_tool(toolset_name, tool_name, arguments)` (the project's
ModelContextProtocol plugin exposes toolsets this way rather than one MCP
tool per editor operation — confirmed live via `list_toolsets` /
`describe_toolset` during exploration, 2026-08-23). This module wraps that
one indirection so the rest of the agent (behaviors.py, loop.py) calls
plain async methods like `start_pie()` / `press_key("Y")` and never touches
JSON-RPC or toolset names directly.

`EditorBridge` takes a `caller` — anything with an async
`call_tool(name, arguments) -> result` method where `result.is_error` is a
bool and `result.content` is a list of objects with a `.text` attribute.
`mcp.Client` satisfies this directly; tests substitute a fake caller (see
tests/test_loop_fake_transport.py) so the loop can be exercised end-to-end
with no running editor.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Protocol

from qa_agent.detectors import window_new_entries
from qa_agent.slate_focus import find_main_window, find_viewport_click_target

EDITOR_APP_TOOLSET = "EditorToolset.EditorAppToolset"
LOGS_TOOLSET = "EditorToolset.LogsToolset"
SCENE_TOOLSET = "editor_toolset.toolsets.scene.SceneTools"
OBJECT_TOOLSET = "editor_toolset.toolsets.object.ObjectTools"
ACTOR_TOOLSET = "editor_toolset.toolsets.actor.ActorTools"
SLATE_TOOLSET = "SlateInspectorToolset.SlateInspectorToolset"

# Generous read timeout for PIE start/stop specifically: these are the two
# calls documented (this project's memory log, 2026-08-14/08-20) to
# sometimes time out client-side while the editor-side operation actually
# completes. A long timeout reduces how often that happens at all; the
# re-probe-via-IsPIERunning fallback in start_pie()/stop_pie() handles the
# rest without hammering the bridge.
_PIE_CALL_TIMEOUT_SECONDS = 90.0


class ToolCallResult(Protocol):
    is_error: bool
    content: list[Any]


class ToolCaller(Protocol):
    async def call_tool(
        self, name: str, arguments: dict[str, Any] | None = None, **kwargs: Any
    ) -> ToolCallResult: ...


class BridgeError(RuntimeError):
    """Raised when the editor's MCP server reports a tool error. Never
    silently swallowed — callers decide whether a given BridgeError is
    fatal (stop the run) or a probe result worth logging and continuing
    past (e.g. a property that legitimately doesn't exist on some actor)."""


@dataclass
class Transform:
    location: dict
    rotation: dict
    scale: dict


class EditorBridge:
    def __init__(self, caller: ToolCaller) -> None:
        self._caller = caller
        self._log_seen_count = 0
        self._viewport_ref: str | None = None
        self._main_window_ref: str | None = None

    # -- low-level ----------------------------------------------------

    async def _call(
        self, toolset_name: str, tool_name: str, arguments: dict[str, Any], *, timeout: float | None = None
    ) -> Any:
        kwargs: dict[str, Any] = {}
        if timeout is not None:
            kwargs["read_timeout_seconds"] = timeout
        result = await self._caller.call_tool(
            "call_tool",
            {"toolset_name": toolset_name, "tool_name": tool_name, "arguments": arguments},
            **kwargs,
        )
        if getattr(result, "is_error", False):
            text = _first_text(result)
            raise BridgeError(f"{toolset_name}.{tool_name} failed: {text}")
        text = _first_text(result)
        if text is None:
            return None
        payload = json.loads(text)
        return payload.get("returnValue")

    # -- PIE lifecycle --------------------------------------------------

    async def is_pie_running(self) -> bool:
        return bool(await self._call(EDITOR_APP_TOOLSET, "IsPIERunning", {}))

    async def start_pie(self, warmup_seconds: float = 2.0) -> bool:
        """Start PIE, tolerating the documented start-call-times-out-but-
        actually-succeeded quirk: on any exception from the call itself, we
        re-probe IsPIERunning once rather than retrying blindly. Returns
        True if PIE ends up running, False otherwise (never raises for the
        timeout case — callers should still check the return value)."""
        options = {
            "bSimulate": False,
            "playMode": "PlayMode_InViewPort",
            "warmupSeconds": warmup_seconds,
        }
        try:
            await self._call(EDITOR_APP_TOOLSET, "StartPIE", {"options": options}, timeout=_PIE_CALL_TIMEOUT_SECONDS)
        except Exception:
            pass  # documented quirk: re-probe instead of assuming failure
        return await self.is_pie_running()

    async def stop_pie(self) -> bool:
        """Mirror of start_pie(): tolerate a timed-out-but-succeeded StopPIE
        call by re-probing. Returns True if PIE ends up stopped."""
        try:
            await self._call(EDITOR_APP_TOOLSET, "StopPIE", {}, timeout=_PIE_CALL_TIMEOUT_SECONDS)
        except Exception:
            pass
        return not await self.is_pie_running()

    # -- actor discovery / properties ------------------------------------

    async def find_actor_ref(self, name_substring: str) -> str | None:
        actors = await self._call(
            SCENE_TOOLSET, "find_actors", {"name": name_substring, "tag": "", "collision_channels": []}
        )
        if not actors:
            return None
        return actors[0]["refPath"]

    async def get_current_level(self) -> str:
        return await self._call(SCENE_TOOLSET, "get_current_level", {})

    async def get_properties(self, ref: str, properties: list[str]) -> dict:
        raw = await self._call(
            OBJECT_TOOLSET, "get_properties", {"instance": {"refPath": ref}, "properties": properties}
        )
        return json.loads(raw) if isinstance(raw, str) else raw

    async def set_properties(self, ref: str, values: dict) -> bool:
        return bool(
            await self._call(
                OBJECT_TOOLSET, "set_properties", {"instance": {"refPath": ref}, "values": json.dumps(values)}
            )
        )

    async def get_actor_transform(self, ref: str) -> dict:
        return await self._call(ACTOR_TOOLSET, "get_actor_transform", {"actor": {"refPath": ref}})

    async def set_actor_transform(
        self, ref: str, location: dict, rotation: dict | None = None, scale: dict | None = None
    ) -> None:
        # The real tool's input schema names this param "xform", not
        # "transform" (confirmed live, 2026-08-23 — the wrong key produced
        # "input param xform is required ... but is missing").
        xform: dict[str, Any] = {"location": location}
        if rotation is not None:
            xform["rotation"] = rotation
        if scale is not None:
            xform["scale"] = scale
        await self._call(ACTOR_TOOLSET, "set_actor_transform", {"actor": {"refPath": ref}, "xform": xform})

    # -- logs (new-entries-only windowing) -------------------------------

    async def get_new_log_entries(self, pattern: str = "") -> list[str]:
        """Returns only entries appended since the last call to this method
        (per detectors.window_new_entries) — the per-cycle "new errors only"
        guarantee lives here so behaviors.py never has to think about it."""
        all_matching = await self._call(
            LOGS_TOOLSET, "GetLogEntries", {"category": "", "pattern": pattern, "maxEntries": 0}
        )
        all_matching = all_matching or []
        new_lines, total = window_new_entries(all_matching, self._log_seen_count)
        self._log_seen_count = total
        return new_lines

    def reset_log_window(self) -> None:
        """Call after a fresh StartPIE so a brand new session's early lines
        aren't miscounted against the previous session's tail length."""
        self._log_seen_count = 0

    # -- input: viewport focus + key press -------------------------------

    async def _snapshot(self, ref: str, max_depth: int = 30) -> str:
        return await self._call(
            SLATE_TOOLSET, "Snapshot", {"ref": ref, "maxDepth": max_depth, "bIncludeSourceLocations": False}
        )

    async def ensure_viewport_focus(self) -> bool:
        """Click into the level viewport so PressKey reaches the game
        instead of whatever editor panel last had focus. Re-resolves refs
        every call since Slate refs are only valid for the session that
        produced them (documented instability) and are cheap to re-find."""
        shallow = await self._snapshot("", max_depth=2)
        window = find_main_window(shallow)
        if window is None:
            return False
        await self._call(SLATE_TOOLSET, "Observe", {"ref": window.ref, "maxDepth": 30})
        deep = await self._snapshot(window.ref, max_depth=30)
        viewport_ref = find_viewport_click_target(deep)
        if viewport_ref is None:
            return False
        clicked = await self._call(
            SLATE_TOOLSET,
            "Click",
            {"ref": viewport_ref, "button": "left", "doubleClick": False,
             "modifiers": {"bShift": False, "bCtrl": False, "bAlt": False, "bCmd": False}},
        )
        return bool(clicked)

    async def press_key(self, key: str) -> bool:
        return bool(await self._call(SLATE_TOOLSET, "PressKey", {"key": key}))


def _first_text(result: ToolCallResult) -> str | None:
    for block in getattr(result, "content", None) or []:
        text = getattr(block, "text", None)
        if text is not None:
            return text
    return None
