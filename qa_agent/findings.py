r"""Finding — the one required shape every detector must produce.

Every finding a detector raises is turned into a `Finding` with exactly the
fields the assignment brief requires (location, error_type, game_context,
evidence, severity, timestamp), plus an occurrence count used for dedupe.
Nothing about this module talks to the editor or the network — it is pure
data plus the dedupe merge, so it is fully unit-testable with canned input.
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict, replace
from datetime import datetime, timezone

# The fixed taxonomy of "what broken means" for this agent. Every finding's
# error_type must be one of these — see README "Break-strategy taxonomy" for
# the plain-language description of each.
ERROR_TYPES = frozenset(
    {
        "runtime_script_error",
        "boundary_break",
        "stuck_state",
        "invariant_violation",
        "sequence_exploit",
        "interaction_no_effect",
    }
)

SEVERITIES = frozenset({"low", "med", "high"})

REQUIRED_FIELDS = (
    "location",
    "error_type",
    "game_context",
    "evidence",
    "severity",
    "timestamp",
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class Finding:
    """One adversarial-QA finding.

    `location`, `error_type`, `game_context`, and `evidence` are free-form
    dicts/strings supplied by the detector that raised the finding — the
    schema guarantee this module makes is that the five REQUIRED_FIELDS keys
    are always present in `to_dict()`, never that their inner shape is fixed
    (different detectors need different location/context detail).
    """

    location: dict
    error_type: str
    game_context: dict
    evidence: str
    severity: str
    timestamp: str = field(default_factory=_utc_now_iso)
    occurrences: int = 1

    def __post_init__(self) -> None:
        if self.error_type not in ERROR_TYPES:
            raise ValueError(
                f"error_type {self.error_type!r} is not in the taxonomy: {sorted(ERROR_TYPES)}"
            )
        if self.severity not in SEVERITIES:
            raise ValueError(f"severity {self.severity!r} must be one of {sorted(SEVERITIES)}")

    def dedupe_key(self) -> tuple:
        """Same error_type + location + evidence text = the same finding.

        Location is reduced to its actor/component identity (not exact world
        position, which legitimately varies run to run for the same bug) so
        that e.g. two "tourniquet placement had no effect" findings from two
        different cycles collapse into one entry with occurrences=2, per the
        brief's dedupe requirement.
        """
        loc_key = (
            self.location.get("level"),
            self.location.get("actor"),
            self.location.get("component"),
        )
        return (self.error_type, loc_key, self.evidence)

    def to_dict(self) -> dict:
        d = asdict(self)
        for f in REQUIRED_FIELDS:
            assert f in d, f"Finding.to_dict() dropped required field {f!r}"
        return d


def dedupe(findings: list[Finding]) -> list[Finding]:
    """Merge findings that share a dedupe_key into one entry with a summed
    occurrence count. Preserves first-seen order and the first occurrence's
    timestamp/evidence (the earliest reproduction is the more useful one to
    keep verbatim).

    Pure: never mutates the input Finding objects, and re-derives each
    merged occurrence count from scratch out of the full input list every
    call. This matters because ReportWriter.flush() calls this repeatedly
    over the SAME growing findings list (fail-closed: a report is written
    after every cycle, not only once at the end) — an earlier version
    incremented `existing.occurrences` in place, which double- and
    triple-counted the same duplicate across repeated flush() calls.
    """
    totals: dict[tuple, int] = {}
    first_seen: dict[tuple, Finding] = {}
    order: list[tuple] = []
    for f in findings:
        key = f.dedupe_key()
        totals[key] = totals.get(key, 0) + f.occurrences
        if key not in first_seen:
            first_seen[key] = f
            order.append(key)
    return [replace(first_seen[key], occurrences=totals[key]) for key in order]
