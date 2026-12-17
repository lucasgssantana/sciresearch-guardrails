"""Unit tests for the orchestration guardrails module (stdlib unittest compatible)."""

from __future__ import annotations

import json
import os
import stat
import tempfile
import unittest
import zipfile
from pathlib import Path

from sciresearch_guardrails.orchestration.docs_operator import (
    DOC_DETECTED,
    DOC_REJECTED,
    DOC_STRUCTURE_VALIDATED,
    scan_once,
)
from sciresearch_guardrails.orchestration.project_isolation import (
    DEFAULT_HANDOFF_TOKEN_THRESHOLD,
    init_project,
    lock_metrics_file,
    preflight_gate,
    verify_locked_metrics,
)


def _write_minimal_docx(path: Path, body_text: str = "CFI = 0.962") -> None:
    doc_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body><w:p><w:r><w:t>{body_text}</w:t></w:r></w:p></w:body>"
        "</w:document>"
    )
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("word/document.xml", doc_xml)


class OrchestrationTests(unittest.TestCase):
    def test_init_project_creates_isolated_layout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = init_project(Path(tmp), "pilot_study")
            self.assertTrue((proj / "PROJECT_MANIFEST.yaml").is_file())
            self.assertTrue((proj / "STATE_LOCK.json").is_file())
            self.assertTrue((proj / "HANDOFF_STATE.md").is_file())
            self.assertTrue((proj / "docs" / "01_Rascunhos_IN").is_dir())
            self.assertTrue((proj / "docs" / "02_Revisao_GATE").is_dir())
            self.assertTrue((proj / "docs" / "03_Limpos_OUT").is_dir())
            self.assertTrue((proj / "logs" / "audit_trail.jsonl").is_file())

            gate = preflight_gate(proj, token_count=12_000)
            self.assertEqual(gate["status"], "PASS")
            self.assertFalse(gate["handoff_required"])

    def test_init_project_rejects_path_traversal(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp,
            self.assertRaisesRegex(ValueError, "Invalid project_id"),
        ):
            init_project(Path(tmp), "../escape")

    def test_locked_metrics_integrity_and_tamper_detection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = init_project(Path(tmp), "metrics_check")
            digest = lock_metrics_file(proj, {"cfi": 0.962, "rmsea": 0.041, "n": 412})
            self.assertEqual(len(digest), 64)

            ok, reason = verify_locked_metrics(proj)
            self.assertTrue(ok)
            self.assertEqual(reason, "ok")

            metrics_path = proj / "stats" / "locked_metrics.json"
            os.chmod(metrics_path, stat.S_IRUSR | stat.S_IWUSR)
            metrics_path.write_text(json.dumps({"cfi": 0.999}), encoding="utf-8")

            ok_after, reason_after = verify_locked_metrics(proj)
            self.assertFalse(ok_after)
            self.assertTrue(reason_after.startswith("sha256_mismatch:"))

            gate = preflight_gate(proj)
            self.assertEqual(gate["status"], "FAILED")
            self.assertTrue(any(issue.startswith("sha256_mismatch:") for issue in gate["issues"]))

    def test_preflight_gate_flags_handoff_at_threshold(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = init_project(Path(tmp), "handoff_check")
            gate = preflight_gate(proj, token_count=DEFAULT_HANDOFF_TOKEN_THRESHOLD)
            self.assertEqual(gate["status"], "PASS")
            self.assertTrue(gate["handoff_required"])

    def test_docs_operator_polling_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = init_project(Path(tmp), "docs_poll")
            draft = proj / "docs" / "01_Rascunhos_IN" / "manuscript_v1.md"
            draft.write_text("# Draft\n\nCFI = 0.962\n", encoding="utf-8")

            first = scan_once(proj)
            self.assertEqual([r["event"] for r in first], [DOC_DETECTED, DOC_STRUCTURE_VALIDATED])
            self.assertEqual(first[-1]["target"], "docs/01_Rascunhos_IN/manuscript_v1.md")
            self.assertEqual(len(str(first[-1]["sha256"])), 64)

            second = scan_once(proj)
            self.assertEqual(second, [])

            draft.write_text("# Draft\n\nCFI = 0.962 (revised)\n", encoding="utf-8")
            third = scan_once(proj)
            self.assertEqual([r["event"] for r in third], [DOC_DETECTED, DOC_STRUCTURE_VALIDATED])

    def test_docs_operator_rejects_empty_and_corrupt_files_idempotently(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = init_project(Path(tmp), "docs_structural")
            inbox = proj / "docs" / "01_Rascunhos_IN"

            # 0-byte DOCX must be rejected
            empty_docx = inbox / "empty.docx"
            empty_docx.write_bytes(b"")

            # Corrupt DOCX (not a ZIP archive)
            corrupt_docx = inbox / "corrupt.docx"
            corrupt_docx.write_bytes(b"not a zip archive")

            # Valid minimal DOCX
            valid_docx = inbox / "valid.docx"
            _write_minimal_docx(valid_docx)

            # Broken JSON & invalid PDF
            bad_json = inbox / "broken.json"
            bad_json.write_text("{invalid json", encoding="utf-8")
            bad_pdf = inbox / "fake.pdf"
            bad_pdf.write_bytes(b"plain text pretending to be pdf")

            emitted = scan_once(proj)
            terminal_by_target = {
                r["target"]: r for r in emitted if r["event"] in {DOC_STRUCTURE_VALIDATED, DOC_REJECTED}
            }

            self.assertEqual(terminal_by_target["docs/01_Rascunhos_IN/empty.docx"]["event"], DOC_REJECTED)
            self.assertEqual(
                terminal_by_target["docs/01_Rascunhos_IN/empty.docx"]["details"]["reason"], "empty_file"
            )
            self.assertEqual(terminal_by_target["docs/01_Rascunhos_IN/corrupt.docx"]["event"], DOC_REJECTED)
            self.assertEqual(
                terminal_by_target["docs/01_Rascunhos_IN/valid.docx"]["event"], DOC_STRUCTURE_VALIDATED
            )
            self.assertEqual(terminal_by_target["docs/01_Rascunhos_IN/broken.json"]["event"], DOC_REJECTED)
            self.assertEqual(terminal_by_target["docs/01_Rascunhos_IN/fake.pdf"]["event"], DOC_REJECTED)

            # Second poll must NOT re-emit rejected or validated files with unchanged hashes
            self.assertEqual(scan_once(proj), [])


if __name__ == "__main__":
    unittest.main()
