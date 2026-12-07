"""Phase 1: append-only provenance log (best-effort, content-free)."""

from __future__ import annotations

import json
import logging

from xuanji_shu.provenance import ProvenanceLog


def test_records_are_append_only_json_lines(tmp_path):
    log = ProvenanceLog(tmp_path / "nested" / "provenance.jsonl")
    assert log.record({"event": "generation", "n": 1})
    assert log.record({"event": "generation", "n": 2})
    entries = [
        json.loads(line)
        for line in log.path.read_text(encoding="utf-8").splitlines()
    ]
    assert [entry["n"] for entry in entries] == [1, 2]
    assert all(entry["recorded_at"] for entry in entries)


def test_write_failure_is_best_effort_and_warns_once(tmp_path, caplog):
    blocker = tmp_path / "not-a-directory"
    blocker.write_text("x", encoding="utf-8")
    log = ProvenanceLog(blocker / "provenance.jsonl")
    with caplog.at_level(logging.WARNING, logger="xuanji_shu.provenance"):
        assert log.record({"event": "generation"}) is False
        assert log.record({"event": "generation"}) is False
    warnings = [
        record.getMessage() for record in caplog.records
        if "provenance write failed" in record.getMessage()
    ]
    assert len(warnings) == 1
