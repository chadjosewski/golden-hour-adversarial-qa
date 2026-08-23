r"""README count-drift guard.

Banked lesson from the sibling repos (A#6/#7/#8): never hand-type a count in
README prose and trust it to stay true. This test loads the report file the
README cites and checks the README's claimed totals against the report's
ACTUAL totals, so a re-run that changes the numbers without updating the
README fails the build instead of shipping a silently wrong claim.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
README_PATH = REPO_ROOT / "README.md"

REPORT_LINK_RE = re.compile(r"`(reports/run-[\w.\-]+\.json)`")


def _readme_text() -> str:
    return README_PATH.read_text(encoding="utf-8")


def _readme_text_unwrapped() -> str:
    # Whitespace-normalized (single spaces) so a hard line-wrap in the
    # README's prose can't defeat a plain substring check the way it would
    # if a claim happened to wrap across a markdown source line.
    return " ".join(_readme_text().split())


def _cited_report_path() -> Path:
    matches = REPORT_LINK_RE.findall(_readme_text())
    assert matches, "README should cite its committed report file path in backticks, e.g. `reports/run-....json`"
    distinct = set(matches)
    assert len(distinct) == 1, f"README cites more than one different report path: {distinct}"
    return REPO_ROOT / matches[0]


def _report_doc() -> dict:
    path = _cited_report_path()
    return json.loads(path.read_text(encoding="utf-8"))


def test_cited_report_file_exists_and_is_committed():
    path = _cited_report_path()
    assert path.exists(), f"README cites {path} but it is not on disk"
    assert path.is_relative_to(REPO_ROOT / "reports")


def test_readme_run_completion_matches_the_report():
    doc = _report_doc()
    run = doc["run"]
    text = _readme_text_unwrapped()
    assert f"{run['cycles_completed']}/{run['cycles_planned']} cycles completed" in text, (
        f"README should state '{run['cycles_completed']}/{run['cycles_planned']} cycles completed' "
        "to match the committed report's run header."
    )
    if run["aborted"]:
        assert "no abort" not in text
    else:
        assert "no abort" in text


def test_readme_totals_match_the_report():
    doc = _report_doc()
    totals = doc["totals"]
    text = _readme_text_unwrapped()
    assert f"{totals['unique_findings']} unique findings" in text, (
        f"README should state '{totals['unique_findings']} unique findings' to match the report's totals."
    )
    assert f"{totals['total_occurrences']} total occurrences" in text, (
        f"README should state '{totals['total_occurrences']} total occurrences' to match the report's totals."
    )


def test_readme_mentions_every_error_type_the_report_actually_found():
    doc = _report_doc()
    text = _readme_text_unwrapped()
    for error_type, count in doc["totals"]["by_error_type"].items():
        occurrences = doc["totals"]["occurrences_by_error_type"][error_type]
        assert error_type in text, f"README should mention error type {error_type!r} present in the report"
        # Cross-check the exact "X unique (Y occurrences)" phrasing used per type.
        pattern = rf"{re.escape(error_type)}` × {count} unique \({occurrences} occurrence"
        assert re.search(pattern, text), (
            f"README should state '{error_type}` × {count} unique ({occurrences} occurrence(s))' "
            "to match the report's per-type totals."
        )


def test_readme_does_not_claim_an_error_type_the_report_never_found():
    from qa_agent.findings import ERROR_TYPES

    doc = _report_doc()
    text = _readme_text_unwrapped()
    found_types = set(doc["totals"]["by_error_type"])
    never_found = ERROR_TYPES - found_types
    for error_type in never_found:
        # These types are allowed to be NAMED (taxonomy definitions, "did not
        # fire" honesty section) but must never be claimed with a nonzero
        # "X unique (" count pattern, which would mean the README asserts a
        # finding that isn't in the committed report.
        pattern = rf"{re.escape(error_type)}` × \d+ unique"
        assert not re.search(pattern, text), (
            f"README claims a count for {error_type!r}, which the committed report never found."
        )
