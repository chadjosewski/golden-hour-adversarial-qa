from __future__ import annotations

import pytest

from qa_agent.findings import Finding, REQUIRED_FIELDS, dedupe


def make_finding(**overrides) -> Finding:
    defaults = dict(
        location={"level": "L_Test", "actor": "BP_Tourniquet_C_0", "component": "TryPlace"},
        error_type="interaction_no_effect",
        game_context={"behavior": "interaction_normal_sequence", "cycle": 1},
        evidence="pressed 'Y' expecting state to change from 'PickedUp'; it did not",
        severity="high",
    )
    defaults.update(overrides)
    return Finding(**defaults)


def test_to_dict_always_has_the_required_fields():
    f = make_finding()
    d = f.to_dict()
    for field_name in REQUIRED_FIELDS:
        assert field_name in d


def test_rejects_unknown_error_type():
    with pytest.raises(ValueError):
        make_finding(error_type="not_a_real_type")


def test_rejects_unknown_severity():
    with pytest.raises(ValueError):
        make_finding(severity="critical")


def test_dedupe_merges_identical_findings_and_counts_occurrences():
    a = make_finding()
    b = make_finding(game_context={"behavior": "interaction_normal_sequence", "cycle": 5})  # different cycle, same signature
    c = make_finding(evidence="a completely different observation", error_type="stuck_state", severity="med",
                      location={"level": "L_Test", "actor": "BP_Pawn_C_0", "component": None})
    merged = dedupe([a, b, c])
    assert len(merged) == 2
    tourniquet_finding = next(m for m in merged if m.error_type == "interaction_no_effect")
    assert tourniquet_finding.occurrences == 2


def test_dedupe_preserves_first_seen_order():
    a = make_finding(error_type="stuck_state", severity="med", evidence="first",
                      location={"level": "L", "actor": "A", "component": None})
    b = make_finding(error_type="boundary_break", severity="high", evidence="second",
                      location={"level": "L", "actor": "B", "component": None})
    merged = dedupe([a, b])
    assert [m.error_type for m in merged] == ["stuck_state", "boundary_break"]


def test_dedupe_is_pure_and_safe_to_call_repeatedly_on_a_growing_list():
    """Regression test: dedupe() must never mutate its input Finding
    objects. ReportWriter.flush() (fail-closed reporting) calls dedupe()
    again on the SAME accumulating list after every cycle, including a
    final call from a `finally` block -- an in-place accumulator here would
    double- or triple-count the same duplicate across those repeated calls."""
    findings: list[Finding] = [make_finding(evidence="same")]

    first = dedupe(findings)
    assert first[0].occurrences == 1
    assert findings[0].occurrences == 1  # the original object must be untouched

    findings.append(make_finding(evidence="same"))
    second = dedupe(findings)
    assert second[0].occurrences == 2

    # Calling dedupe() again on the SAME (unchanged) list must be idempotent.
    third = dedupe(findings)
    assert third[0].occurrences == 2
    assert findings[0].occurrences == 1  # still untouched after three calls


def test_dedupe_does_not_merge_across_different_locations():
    a = make_finding(location={"level": "L", "actor": "BP_Tourniquet_C_0", "component": "TryPlace"})
    b = make_finding(location={"level": "L", "actor": "BP_Tourniquet_C_1", "component": "TryPlace"})
    merged = dedupe([a, b])
    assert len(merged) == 2
