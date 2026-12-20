"""Regression tests for JSONL line splitting with Unicode line separators."""

from __future__ import annotations

import json
from pathlib import Path

from backend.shared.storage import read_jsonl, write_jsonl
from backend.viewer.export import check_source_files


def test_read_jsonl_preserves_unicode_line_separators(tmp_path: Path) -> None:
    records = [
        {"id": 1, "definition": "before\x85after"},
        {"id": 2, "definition": "before\u2028middle\u2029after"},
    ]
    path = tmp_path / "sample.jsonl"
    write_jsonl(path, records)

    assert read_jsonl(path) == records
    check_source_files([str(path)])


def test_read_jsonl_handles_crlf_line_endings(tmp_path: Path) -> None:
    records = [
        {"id": 1, "text": "alpha\x85beta"},
        {"id": 2, "text": "gamma\u2028delta"},
    ]
    path = tmp_path / "crlf.jsonl"
    payload = "\r\n".join(json.dumps(record, ensure_ascii=False) for record in records) + "\r\n"
    path.write_bytes(payload.encode("utf-8"))

    assert read_jsonl(path) == records
    check_source_files([str(path)])
