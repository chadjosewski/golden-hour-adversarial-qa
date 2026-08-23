r"""Report writer — turns a run's findings into reports/run-<stamp>.json.

Fail-closed: `ReportWriter.flush()` is safe to call at any point, including
from an exception handler, so a crash mid-loop still produces the best
report we have rather than nothing (see loop.py's try/finally).
"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from qa_agent.findings import Finding, REQUIRED_FIELDS, dedupe


@dataclass
class RunHeader:
    level: str
    cycles_planned: int
    cycles_completed: int = 0
    started_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds"))
    ended_at: str | None = None
    aborted: bool = False
    abort_reason: str | None = None

    def to_dict(self) -> dict:
        return {
            "level": self.level,
            "cycles_planned": self.cycles_planned,
            "cycles_completed": self.cycles_completed,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "aborted": self.aborted,
            "abort_reason": self.abort_reason,
        }


class ReportWriter:
    """Accumulates findings during a run and writes the JSON report.

    Usage:
        writer = ReportWriter(header, out_path)
        ...
        writer.add(finding)
        ...
        writer.flush()   # safe to call more than once; always overwrites
                          # out_path with the current state.
    """

    def __init__(self, header: RunHeader, out_path: Path | str) -> None:
        self.header = header
        self.out_path = Path(out_path)
        self._findings: list[Finding] = []

    def add(self, finding: Finding) -> None:
        self._findings.append(finding)

    def add_all(self, findings: list[Finding]) -> None:
        self._findings.extend(findings)

    def build_document(self) -> dict:
        deduped = dedupe(self._findings)
        totals_by_type = Counter(f.error_type for f in deduped)
        # Total occurrences (not just unique findings) so the header reflects
        # how often each error type actually fired, dedupe or not.
        occurrence_totals = Counter()
        for f in deduped:
            occurrence_totals[f.error_type] += f.occurrences
        doc = {
            "run": self.header.to_dict(),
            "totals": {
                "unique_findings": len(deduped),
                "total_occurrences": sum(f.occurrences for f in deduped),
                "by_error_type": dict(sorted(totals_by_type.items())),
                "occurrences_by_error_type": dict(sorted(occurrence_totals.items())),
            },
            "findings": [f.to_dict() for f in deduped],
        }
        # Schema self-check: every finding entry always carries the required
        # fields, even under fail-closed flush from a partially-completed run.
        for entry in doc["findings"]:
            for required in REQUIRED_FIELDS:
                assert required in entry
        return doc

    def flush(self) -> dict:
        doc = self.build_document()
        self.out_path.parent.mkdir(parents=True, exist_ok=True)
        self.out_path.write_text(json.dumps(doc, indent=2), encoding="utf-8")
        return doc
