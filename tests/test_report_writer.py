from __future__ import annotations

import json

from qa_agent.findings import Finding, REQUIRED_FIELDS
from qa_agent.report import ReportWriter, RunHeader


def make_finding(error_type="interaction_no_effect", evidence="ev", actor="A") -> Finding:
    return Finding(
        location={"level": "L_Test", "actor": actor, "component": None},
        error_type=error_type,
        game_context={"behavior": "b", "cycle": 0},
        evidence=evidence,
        severity="med",
    )


def test_build_document_schema_always_present_even_with_zero_findings():
    header = RunHeader(level="L_Test", cycles_planned=5)
    writer = ReportWriter(header, "unused.json")
    doc = writer.build_document()
    assert doc["run"]["level"] == "L_Test"
    assert doc["totals"]["unique_findings"] == 0
    assert doc["findings"] == []


def test_build_document_dedupes_and_totals_by_type():
    header = RunHeader(level="L_Test", cycles_planned=5)
    writer = ReportWriter(header, "unused.json")
    writer.add(make_finding(evidence="same"))
    writer.add(make_finding(evidence="same"))  # duplicate -> occurrences=2
    writer.add(make_finding(error_type="stuck_state", evidence="different", actor="B"))
    doc = writer.build_document()
    assert doc["totals"]["unique_findings"] == 2
    assert doc["totals"]["total_occurrences"] == 3
    assert doc["totals"]["by_error_type"] == {"interaction_no_effect": 1, "stuck_state": 1}
    assert doc["totals"]["occurrences_by_error_type"] == {"interaction_no_effect": 2, "stuck_state": 1}
    for entry in doc["findings"]:
        for field_name in REQUIRED_FIELDS:
            assert field_name in entry


def test_flush_writes_valid_json_to_disk(tmp_path):
    out_path = tmp_path / "run-test.json"
    header = RunHeader(level="L_Test", cycles_planned=1)
    writer = ReportWriter(header, out_path)
    writer.add(make_finding())
    doc = writer.flush()
    assert out_path.exists()
    on_disk = json.loads(out_path.read_text(encoding="utf-8"))
    assert on_disk == doc


def test_flush_is_fail_closed_and_repeatable(tmp_path):
    """Simulates the loop's crash-recovery path: flush() with zero findings
    collected still produces a valid, readable report."""
    out_path = tmp_path / "nested" / "run-test.json"
    header = RunHeader(level="L_Test", cycles_planned=10)
    header.aborted = True
    header.abort_reason = "BridgeError: StartPIE did not result in a running session"
    writer = ReportWriter(header, out_path)
    doc = writer.flush()
    assert out_path.exists()
    assert doc["run"]["aborted"] is True
    assert doc["findings"] == []
    # Calling flush() again (e.g. from a finally block after more findings
    # arrived) must not error and must reflect the latest state.
    writer.add(make_finding())
    doc2 = writer.flush()
    assert doc2["totals"]["unique_findings"] == 1
