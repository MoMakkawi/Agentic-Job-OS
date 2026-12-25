"""Unit tests for shared standard logging (console + structured JSONL)."""

from __future__ import annotations

import json
import logging
from pathlib import Path

from shared.logging import configure_logging, get_logger, log_event


def test_standard_logging_console_and_jsonl(tmp_path: Path, capsys):
    log_path = tmp_path / "logs" / "pipeline.jsonl"
    configure_logging(level="INFO", log_file=log_path)
    # Repeated call must not duplicate handlers.
    configure_logging(level="INFO", log_file=log_path)

    log = get_logger("scoring")
    log_event(log, logging.INFO, "Scored batch complete", scored=42, elapsed_sec=1.25)

    out = capsys.readouterr().out
    assert "| INFO  | scoring     | Scored batch complete" in out
    assert out.count("Scored batch complete") == 1

    assert log_path.exists()
    lines = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(lines) == 1
    ev = lines[0]
    assert ev["level"] == "INFO"
    assert ev["layer"] == "scoring"
    assert ev["message"] == "Scored batch complete"
    assert ev["data"] == {"scored": 42, "elapsed_sec": 1.25}
    assert "ts" in ev
