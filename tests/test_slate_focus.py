from __future__ import annotations

from qa_agent.slate_focus import find_main_window, find_viewport_click_target

# Trimmed from a real SlateInspectorToolset.Snapshot capture taken against
# the running GoldenHour editor during live exploration (2026-08-23) — see
# README "How the agent was built". The full capture is ~130 lines; this
# keeps only what the parser actually looks at: the window headers and the
# splitter chain that turned out to BE the level viewport's click target.
SHALLOW_SNAPSHOT = (
    'window "GoldenHour - Unreal Editor" [focused] [pos=0,0 size=2560,1392] [ref=w1]\n'
    "  image [pos=0,0 size=2560,1392] [ref=i1]\n"
    'window "Message Log" [pos=-1944,1509 size=1334,424] [ref=w2]\n'
    "  image [pos=-1944,1509 size=1334,424] [ref=i4]\n"
    'window "Content Browser" [pos=-1944,0 size=1336,1040] [ref=w3]\n'
    "  image [pos=-1944,0 size=1336,1040] [ref=i7]\n"
)

DEEP_SNAPSHOT = (
    'window "GoldenHour - Unreal Editor" [focused] [pos=0,0 size=2560,1392] [ref=w1]\n'
    '  tab "L_VRPawnValidation" [pos=148,38 size=210,31] [ref=t2]\n'
    "  button \"Pause\" [pos=722,93 size=34,28] [ref=b9]\n"
    "  splitter [pos=6,153 size=2552,1254] [ref=sp2]\n"
    "    splitter [pos=6,153 size=1575,1254] [ref=sp3]\n"
    "      splitter [pos=6,153 size=1575,1254] [ref=sp4]\n"
    "        splitter [pos=6,153 size=1575,1254] [ref=sp5]\n"
    "          splitter [pos=6,153 size=1575,1254] [ref=sp6]\n"
    "    splitter [pos=2376,153 size=972,1254] [ref=sp7]\n"
    "      image [pos=2376,191 size=972,0] [ref=i28]\n"
    '  button "Content Drawer" [pos=4,2043 size=129,28] [ref=b20]\n'
)


def test_find_main_window_prefers_title_match():
    window = find_main_window(SHALLOW_SNAPSHOT, title_contains="Unreal Editor")
    assert window is not None
    assert window.ref == "w1"
    assert window.title == "GoldenHour - Unreal Editor"


def test_find_main_window_falls_back_to_focused_flag():
    text = 'window "Some Other App" [pos=0,0 size=10,10] [ref=wA]\nwindow "Focused One" [focused] [pos=0,0 size=10,10] [ref=wB]\n'
    window = find_main_window(text, title_contains="Unreal Editor")
    assert window is not None
    assert window.ref == "wB"


def test_find_main_window_returns_none_on_empty_snapshot():
    assert find_main_window("") is None


def test_find_viewport_click_target_picks_the_largest_innermost_splitter():
    # sp2 (the outer container spanning BOTH the viewport and the side
    # panel) has the single largest area of anything in the tree -- picking
    # by area alone would wrongly select it. sp3..sp6 all share the next
    # largest area (1575*1254); sp6 is the most deeply indented (innermost)
    # of that run and is the ref that actually worked live.
    assert find_viewport_click_target(DEEP_SNAPSHOT) == "sp6"


def test_find_viewport_click_target_none_when_no_splitters():
    assert find_viewport_click_target('window "X" [pos=0,0 size=10,10] [ref=w1]\n  image [pos=0,0 size=1,1] [ref=i1]\n') is None
