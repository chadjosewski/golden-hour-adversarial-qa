r"""Slate viewport focus — parsing SlateInspectorToolset.Snapshot text.

SlateInspectorToolset.PressKey sends the key to "the currently focused Slate
widget", not to the game. In this editor, pressing a debug key only reaches
the pawn's input events after clicking into the level viewport's widget —
confirmed during live exploration (2026-08-23): pressing a key immediately
after selecting the main editor window produced no log line at all, but
clicking the viewport-region splitter first, then pressing the same key,
produced the pawn's own LogBlueprintUserMessages line every time.

The viewport itself renders as a raw surface with no descendant widgets in
the accessibility tree, so there is no "viewport" label to search for.
Empirically the real editor's layout is: an outer splitter dividing the
whole work area into a viewport side and a Details/Outliner side, and on the
viewport side a chain of several splitters sharing IDENTICAL bounds (a
toolbar/overlay wrapper chain with no other content) nested one inside the
other, with the true viewport surface at the bottom of that chain, itself
a LEAF (no children of any kind). Picking by area alone is not enough — the
single outer splitter that contains both sides has a larger area than
either side alone. The rule that matched what actually worked live
(2026-08-23): find every "leaf splitter" (a splitter with no further
splitter anywhere beneath it in the tree — the snapshot's indentation is
the depth-first nesting signal, so "beneath it" means every following line
more indented than it, until the next line at its own indent or shallower)
and, among those leaf splitters, pick the one with the largest area. That
correctly lands on the innermost viewport-side splitter rather than either
the outer two-sided container or the (smaller) Details/Outliner side.
tests/test_slate_focus.py exercises this against a fixture shaped like that
real capture, including the outer-container trap.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_WINDOW_RE = re.compile(
    r'window\s+"([^"]*)"\s*(\[focused\]\s*)?\[pos=[-\d]+,[-\d]+ size=(\d+),(\d+)\]\s*\[ref=(\w+)\]'
)
_SPLITTER_LINE_RE = re.compile(r"^( *)splitter\s*\[pos=[-\d]+,[-\d]+ size=(\d+),(\d+)\]\s*\[ref=(\w+)\]")


@dataclass
class WindowRef:
    title: str
    focused: bool
    ref: str
    width: int
    height: int


def find_main_window(snapshot_text: str, title_contains: str = "Unreal Editor") -> WindowRef | None:
    """Parse a shallow (top-level) Snapshot and return the main editor
    window ref: prefer one whose title contains `title_contains`, else the
    one marked [focused], else the first window found."""
    windows = [
        WindowRef(title=m.group(1), focused=bool(m.group(2)), ref=m.group(5),
                   width=int(m.group(3)), height=int(m.group(4)))
        for m in _WINDOW_RE.finditer(snapshot_text)
    ]
    if not windows:
        return None
    for w in windows:
        if title_contains.lower() in w.title.lower():
            return w
    for w in windows:
        if w.focused:
            return w
    return windows[0]


def find_viewport_click_target(deep_snapshot_text: str) -> str | None:
    """Parse a deep Snapshot of the main window subtree and return the ref
    of the splitter most likely to BE the level viewport: the largest-area
    LEAF splitter (see module docstring for why "leaf", not "largest
    overall", is the rule that actually worked live)."""
    lines = deep_snapshot_text.splitlines()
    rows: list[tuple[int, bool, int | None, str | None]] = []  # (indent, is_splitter, area, ref)
    for line in lines:
        stripped = line.lstrip(" ")
        indent = len(line) - len(stripped)
        m = _SPLITTER_LINE_RE.match(line)
        if m:
            width, height, ref = int(m.group(2)), int(m.group(3)), m.group(4)
            rows.append((indent, True, width * height, ref))
        else:
            rows.append((indent, False, None, None))

    best_area = -1
    best_ref: str | None = None
    n = len(rows)
    for i, (indent, is_splitter, area, ref) in enumerate(rows):
        if not is_splitter or not area:
            continue
        has_splitter_descendant = False
        for j in range(i + 1, n):
            child_indent = rows[j][0]
            if child_indent <= indent:
                break
            if rows[j][1]:
                has_splitter_descendant = True
                break
        if has_splitter_descendant:
            continue  # a wrapper splitter, not the leaf we want
        if area > best_area:
            best_area = area
            best_ref = ref
    return best_ref
