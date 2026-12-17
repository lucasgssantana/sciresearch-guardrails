"""Unit tests for the orchestration guardrails module."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from sciresearch_guardrails.orchestration.docs_operator import scan_once
from sciresearch_guardrails.orchestration.project_isolation import (
    DEFAULT_HANDOFF_TOKEN_THRESHOLD,
    init_project,
    lock_metrics_file,
    preflight_gate,
    verify_locked_metrics,
)


def test_init_project_creates_isolated_layout(tmp_path: Path) -> None:
    proj = init_project(tmp_path, "pilot_study")
    assert (proj / "PROJECT_MANIFEST.yaml").is_file()
    assert (proj / "STATE_LOCK.json").is_file()
    assert (proj / "HANDOFF_STATE.md").is_file()
    assert (proj / "docs" / "01_Rascunhos_IN").is_dir()
    assert (proj / "docs" / "02_Revisao_GATE").is_dir()
    assert (proj / "docs" / "03_Limpos_OUT").is_dir()
    assert (proj / "logs" / "audit_trail.jsonl").is_file()

    gate = preflight_gate(proj, token_count=12_000)
    assert gate["status"] == "PASS"
    assert gate["handoff_required"] is False


def test_init_project_rejects_path_traversal(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="Invalid project_id"):
        init_project(tmp_path, "../escape")


def test_locked_metrics_integrity_and_tamper_detection(tmp_path: Path) -> None:
    proj = init_project(tmp_path, "metrics_check")
    digest = lock_metrics_file(proj, {"cfi": 0.962, "rmsea": 0.041, "n": 412})
    assert len(digest) == 64

    ok, reason = verify_locked_metrics(proj)
    assert ok is True
    assert reason == "ok"

    metrics_path = proj / "stats" / "locked_metrics.json"
    os.chmod(metrics_path, stat.S_IRUSR | stat.S_IWUSR)
    metrics_path.write_text(json.dumps({"cfi": 0.999}), encoding="utf-8")

    ok_after, reason_after = verify_locked_metrics(proj)
    assert ok_after is False
    assert reason_after.startswith("sha256_mismatch:")

    gate = preflight_gate(proj)
    assert gate["status"] == "FAILED"
    assert any(issue.startswith("sha256_mismatch:") for issue in gate["issues"])


def test_preflight_gate_flags_handoff_at_threshold(tmp_path: Path) -> None:
    proj = init_project(tmp_path, "handoff_check")
    gate = preflight_gate(proj, token_count=DEFAULT_HANDOFF_TOKEN_THRESHOLD)
    assert gate["status"] == "PASS"
    assert gate["handoff_required"] is True


def test_docs_operator_polling_is_idempotent(tmp_path: Path) -> None:
    proj = init_project(tmp_path, "docs_poll")
    draft = proj / "docs" / "01_Rascunhos_IN" / "manuscript_v1.md"
    draft.write_text("# Draft\n\nCFI = 0.962\n", encoding="utf-8")

    first = scan_once(proj)
    assert len(first) == 1
    assert first[0]["event"] == "DOC_VALIDATED"
    assert first[0]["target"] == "docs/01_Rascunhos_IN/manuscript_v1.md"
    assert len(str(first[0]["sha256"])) == 64

    second = scan_once(proj)
    assert second == []

    draft.write_text("# Draft\n\nCFI = 0.962 (revised)\n", encoding="utf-8")
    third = scan_once(proj)
    assert len(third) == 1
