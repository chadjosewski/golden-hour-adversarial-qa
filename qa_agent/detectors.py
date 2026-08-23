r"""Detectors — the pure "what does broken mean" logic.

Every function here takes plain data (log lines, position dicts, state
strings) and returns a plain verdict. None of them talk to the editor or the
network, which is what makes them unit-testable on canned input with no
running game (see tests/test_detectors.py). The MCP-driving code in
editor_ops.py/behaviors.py is the only layer that feeds these functions live
data and turns a positive verdict into a qa_agent.findings.Finding.

Taxonomy (mirrors qa_agent.findings.ERROR_TYPES — see README for the
plain-language version of each):

  runtime_script_error  -- a NEW Output Log line (since the last cycle's
                            snapshot) matches a Blueprint runtime-error
                            signature: Accessed None, an out-of-range array
                            access, a failed ensure/check, or an explicit
                            Error-severity LogScript/LogBlueprint line.
  boundary_break         -- the pawn ends up outside the level's playable
                            volume, or is in uninterrupted free-fall (no
                            floor ever catches it) after being placed at a
                            hostile position.
  stuck_state             -- a legal teleport/move command is issued and the
                            actor's position afterward is unchanged from
                            before the command.
  invariant_violation     -- a gameplay value that must stay in a fixed valid
                            range (e.g. a 0..1 normalized stat) is observed
                            outside that range after a write.
  sequence_exploit        -- an interaction fires out of its required order
                            (e.g. "tighten" before "place") and the game
                            state visibly advances anyway, when it should
                            have refused.
  interaction_no_effect   -- an interaction that is supposed to change state
                            (fired in the correct order, on a valid target)
                            produces no observable state change at all. This
                            is the tourniquet-placement bug's signature.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# ---------------------------------------------------------------------------
# runtime_script_error: Output Log pattern matching
# ---------------------------------------------------------------------------

# Each pattern is (name, compiled regex). Matched against NEW log lines only
# (see window_new_entries) so the same startup/compile noise never re-fires
# every cycle. Patterns are deliberately specific to Blueprint/script runtime
# failures, not general "Warning:"/"Error:" noise (the editor logs plenty of
# both that are not gameplay bugs — e.g. asset-compile warnings).
LOG_ERROR_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("accessed_none", re.compile(r"Accessed None", re.IGNORECASE)),
    ("index_out_of_range", re.compile(r"Attempted to access (?:index|array)", re.IGNORECASE)),
    ("ensure_failed", re.compile(r"Ensure condition failed", re.IGNORECASE)),
    ("assertion_failed", re.compile(r"Assertion failed", re.IGNORECASE)),
    (
        "script_error_severity",
        re.compile(r"Log(?:Script|BlueprintUserMessages|Blueprint):\s*Error:", re.IGNORECASE),
    ),
    ("infinite_loop", re.compile(r"Infinite Loop", re.IGNORECASE)),
    ("null_pointer", re.compile(r"nullptr|null pointer", re.IGNORECASE)),
)


def find_runtime_errors(lines: list[str]) -> list[dict]:
    """Return one entry per NEW log line matching a runtime-error pattern.

    `lines` should already be windowed to "new since last cycle" — this
    function does no deduping or windowing of its own, only pattern
    classification, so it stays trivially testable on a canned list.
    """
    hits: list[dict] = []
    for line in lines:
        for name, pattern in LOG_ERROR_PATTERNS:
            if pattern.search(line):
                hits.append({"pattern": name, "line": line})
                break  # one classification per line is enough
    return hits


def find_rejection_line(lines: list[str], verb: str) -> str | None:
    """Repair cycle 1 (verifier correction, 2026-08-23): a verb that fires
    but produces no state change is only a genuine `interaction_no_effect`
    bug if the game says NOTHING about why. This game's Blueprint verbs log
    an explicit "<Verb> rejected: <reason>" line whenever they correctly
    refuse (out-of-range, wrong sequence, etc.) — confirmed live for
    TryPlace ("not over the leg snap volume"), TryPickUp ("only reachable
    from Stowed"), and TrySecure ("sequence incomplete..."). Ground-truthing
    a no-op against this log line, instead of only inferring it from
    position/rank math, is what separates "correctly guarded" from "silently
    broken" — the exact distinction the first live run got wrong.

    Returns the first matching line, or None if the verb produced no
    rejection message in `lines` (which should already be windowed to "new
    since the last check" — see window_new_entries).
    """
    pattern = re.compile(rf"{re.escape(verb)}\s+rejected", re.IGNORECASE)
    for line in lines:
        if pattern.search(line):
            return line
    return None


def window_new_entries(all_lines: list[str], previously_seen: int) -> tuple[list[str], int]:
    """Slice `all_lines` (chronological, monotonically-growing per PIE
    session) down to only the entries added since `previously_seen`.

    GetLogEntries has no server-side cursor, so this client-side windowing is
    how the agent avoids re-flagging the same error every cycle. If the
    returned log is SHORTER than what we'd previously seen (a new PIE session
    started and the session log file reset), treat everything currently
    present as new rather than raising or returning nothing silently.
    """
    total = len(all_lines)
    if total < previously_seen:
        return list(all_lines), total
    return list(all_lines[previously_seen:]), total


# ---------------------------------------------------------------------------
# boundary_break / stuck_state: position-series detectors
# ---------------------------------------------------------------------------


def is_stuck(before: dict, after: dict, commanded: dict, tolerance: float = 5.0) -> bool:
    """True if a legal move command asked for a real change (commanded !=
    before, beyond tolerance) but the actor's position afterward matches
    `before` (within tolerance) instead of `commanded`."""
    commanded_a_real_move = distance(before, commanded) > tolerance
    position_actually_moved = distance(before, after) > tolerance
    return commanded_a_real_move and not position_actually_moved


def is_falling(z_samples: list[float], min_drop: float = 50.0, noise_tolerance: float = 2.0) -> bool:
    """True if a sequence of Z samples (time order) drops by more than
    `min_drop` total, never meaningfully rises anywhere in the series (no
    sample rises more than `noise_tolerance` above the one before it), AND
    is STILL dropping in the final interval — i.e. uninterrupted free-fall
    that has not yet arrested by the last sample. A big early drop that then
    plateaus (the actor fell once and came to rest, however far down) is not
    "still falling" and must not match."""
    if len(z_samples) < 2:
        return False
    total_drop = z_samples[0] - z_samples[-1]
    if total_drop <= min_drop:
        return False
    for prev, cur in zip(z_samples, z_samples[1:]):
        if cur - prev > noise_tolerance:
            return False
    last_drop = z_samples[-2] - z_samples[-1]
    return last_drop > noise_tolerance


def is_outside_bounds(position: dict, bounds: dict) -> bool:
    """`bounds` = {"min": {"x","y","z"}, "max": {"x","y","z"}}."""
    lo, hi = bounds["min"], bounds["max"]
    return not (
        lo["x"] <= position["x"] <= hi["x"]
        and lo["y"] <= position["y"] <= hi["y"]
        and lo["z"] <= position["z"] <= hi["z"]
    )


def distance(a: dict, b: dict) -> float:
    """Euclidean distance between two {"x","y","z"} position dicts. Public
    because behaviors.py also needs it (e.g. pawn↔casualty proximity
    evidence for interaction probes), not just the detectors in this module."""
    return (
        (a["x"] - b["x"]) ** 2 + (a["y"] - b["y"]) ** 2 + (a["z"] - b["z"]) ** 2
    ) ** 0.5


# ---------------------------------------------------------------------------
# invariant_violation: value-range checks
# ---------------------------------------------------------------------------


def is_out_of_unit_range(value: float, low: float = 0.0, high: float = 1.0) -> bool:
    """True if a value meant to stay normalized in [low, high] is not."""
    return value < low or value > high


# ---------------------------------------------------------------------------
# sequence_exploit / interaction_no_effect: state-machine checks
# ---------------------------------------------------------------------------


def no_effect(before_state: str, after_state: str) -> bool:
    """True if an interaction that should have changed state left it
    unchanged. Trivial equality, named for the taxonomy it backs."""
    return before_state == after_state


def sequence_violation(before_rank: int, after_rank: int, precondition_rank: int) -> bool:
    """True if a verb whose precondition required at least `precondition_rank`
    of prior progress fired anyway (state advanced: after_rank > before_rank)
    despite the state sitting BELOW that precondition beforehand
    (before_rank < precondition_rank). Ranks come from StateOrderTracker,
    which discovers a state machine's progression empirically from the
    literal state strings observed live, rather than this module guessing
    an engine's actual enum member names."""
    precondition_met = before_rank >= precondition_rank
    advanced = after_rank > before_rank
    return (not precondition_met) and advanced


@dataclass
class StateOrderTracker:
    """Builds a state machine's progression order empirically: the first
    time a state string is observed, it is appended to the order and gets
    the next rank. Two calls with the same string always return the same
    rank. This lets sequence_violation() reason about "did this advance
    further than before" without the caller having to already know (or
    guess) an engine's literal enum member names up front."""

    _order: list[str] | None = None

    def __post_init__(self) -> None:
        if self._order is None:
            self._order = []

    def rank(self, state: str) -> int:
        assert self._order is not None
        if state not in self._order:
            self._order.append(state)
        return self._order.index(state)

    @property
    def order(self) -> list[str]:
        assert self._order is not None
        return list(self._order)


@dataclass
class BoundsBox:
    """Convenience wrapper so behaviors.py can build a padded bounds dict
    from evidence (the level's NavMeshBoundsVolume) without repeating the
    dict shape at every call site."""

    min_x: float
    min_y: float
    min_z: float
    max_x: float
    max_y: float
    max_z: float

    def to_dict(self) -> dict:
        return {
            "min": {"x": self.min_x, "y": self.min_y, "z": self.min_z},
            "max": {"x": self.max_x, "y": self.max_y, "z": self.max_z},
        }
