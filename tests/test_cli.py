from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from qa_agent.cli import DEFAULT_CYCLES, DEFAULT_URL, default_out_path, parse_args, resolve_out_path


def test_defaults():
    args = parse_args([])
    assert args.cycles == DEFAULT_CYCLES
    assert args.url == DEFAULT_URL
    assert args.out is None


def test_overrides():
    args = parse_args(["--cycles", "5", "--out", "reports/custom.json", "--url", "http://localhost:9999/mcp"])
    assert args.cycles == 5
    assert args.out == "reports/custom.json"
    assert args.url == "http://localhost:9999/mcp"


def test_default_out_path_uses_utc_timestamp_under_reports():
    when = datetime(2026, 8, 23, 12, 34, 56, tzinfo=timezone.utc)
    path = default_out_path(when)
    assert path == Path("reports") / "run-20260823-123456.json"


def test_resolve_out_path_prefers_explicit_out():
    args = parse_args(["--out", "somewhere/else.json"])
    assert resolve_out_path(args) == Path("somewhere/else.json")


def test_resolve_out_path_falls_back_to_default(monkeypatch):
    args = parse_args([])
    resolved = resolve_out_path(args)
    assert resolved.parent == Path("reports")
    assert resolved.name.startswith("run-")
    assert resolved.name.endswith(".json")
