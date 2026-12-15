"""Unit tests for portable hook entrypoints."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SRC_ROOT = str(Path(__file__).resolve().parents[1] / "src")


def _run_hook(
    module_name: str,
    payload: dict[str, object] | None,
    args: list[str] | None = None,
    env_extra: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = SRC_ROOT
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    if env_extra:
        env.update(env_extra)
    cmd = [sys.executable, "-B", "-m", f"sciresearch_guardrails.hooks.{module_name}", *(args or [])]
    return subprocess.run(
        cmd,
        input=json.dumps(payload) if payload is not None else "",
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        check=False,
    )


class HooksTests(unittest.TestCase):
    def test_hpc_queue_guard_blocks_direct_ml_and_allows_safe(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            ml_script = tmp_dir / "train.py"
            ml_script.write_text("import sklearn\n", encoding="utf-8")

            res_block = _run_hook(
                "hpc_queue_guard",
                {
                    "tool_name": "Bash",
                    "cwd": str(tmp_dir),
                    "tool_input": {"command": f"python {ml_script.name}"},
                },
            )
            self.assertEqual(res_block.returncode, 0)
            data = json.loads(res_block.stdout)
            self.assertEqual(data["hookSpecificOutput"]["permissionDecision"], "deny")

            res_safe = _run_hook(
                "hpc_queue_guard",
                {"tool_name": "Bash", "cwd": str(tmp_dir), "tool_input": {"command": "git status"}},
            )
            self.assertEqual(res_safe.returncode, 0)
            self.assertEqual(res_safe.stdout.strip(), "")

            heavy_docx = tmp_dir / "big.docx"
            heavy_docx.write_bytes(b"0" * 2048)
            res_docx = _run_hook(
                "hpc_queue_guard",
                {
                    "tool_name": "Bash",
                    "cwd": str(tmp_dir),
                    "tool_input": {"command": f"cat {heavy_docx.name}"},
                },
                env_extra={"SCIRESEARCH_DOCX_MAX_BYTES": "1024"},
            )
            self.assertEqual(res_docx.returncode, 0)
            self.assertEqual(json.loads(res_docx.stdout)["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_post_manuscript_audit_alerts_and_silent_when_clean(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            out_dir = tmp_dir / "audit_outputs"
            out_dir.mkdir()
            (out_dir / "res.csv").write_text("metric,val\nauc,0.82\n", encoding="utf-8")

            ms = tmp_dir / "draft.md"
            ms.write_text("Claim (Missing, 2024) with AUC = 0.99.\n\n## References\n", encoding="utf-8")
            res_alert = _run_hook(
                "post_manuscript_audit",
                {"tool_name": "Edit", "tool_input": {"file_path": str(ms)}},
            )
            self.assertEqual(res_alert.returncode, 0)
            ctx = json.loads(res_alert.stdout)["hookSpecificOutput"]["additionalContext"]
            self.assertIn("CITATION_MISSING_REF", ctx)
            self.assertIn("ORPHAN_NUMBER", ctx)

            ms.write_text(
                "Claim (Valid, 2021) with AUC = 0.82.\n\n## References\n"
                "Valid, A. (2021). Good paper. Journal. https://doi.org/10.1000/a\n",
                encoding="utf-8",
            )
            res_clean = _run_hook(
                "post_manuscript_audit",
                {"tool_name": "Edit", "tool_input": {"file_path": str(ms)}},
            )
            self.assertEqual(res_clean.returncode, 0)
            self.assertEqual(res_clean.stdout.strip(), "")

    def test_live_state_and_context_sentinel(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            csv_file = tmp_dir / "sensitive.csv"
            csv_file.write_text("secret_col,val\nPRIVATE_TOKEN_DO_NOT_LEAK,42\n", encoding="utf-8")

            res_pre = _run_hook(
                "live_state",
                {"hook_event_name": "PreCompact", "cwd": str(tmp_dir)},
                ["--mode", "precompact", "--cwd", str(tmp_dir)],
            )
            self.assertEqual(res_pre.returncode, 0)
            state_md = tmp_dir / ".claude" / "LIVE_STATE.md"
            self.assertTrue(state_md.is_file())
            txt = state_md.read_text(encoding="utf-8")
            self.assertLess(len(txt.encode("utf-8")), 1500)
            self.assertIn("2 lines", txt)
            self.assertNotIn("PRIVATE_TOKEN_DO_NOT_LEAK", txt)

            res_ss = _run_hook("live_state", None, ["--mode", "sessionstart", "--cwd", str(tmp_dir)])
            self.assertEqual(res_ss.returncode, 0)
            self.assertIn("LIVE_STATE", res_ss.stdout)

            tx = tmp_dir / "tx.jsonl"
            state_file = tmp_dir / "sentinel_state.json"

            def _write_tx(tokens: int) -> None:
                entry = {
                    "type": "assistant",
                    "isSidechain": False,
                    "message": {"model": "sonnet", "usage": {"input_tokens": tokens}},
                }
                tx.write_text(json.dumps(entry) + "\n", encoding="utf-8")

            _write_tx(75_000)
            res_warn = _run_hook(
                "context_sentinel",
                {
                    "session_id": "s1",
                    "cwd": str(tmp_dir),
                    "transcript_path": str(tx),
                    "prompt": "Run reviewer 2 check",
                },
                env_extra={
                    "SCIRESEARCH_CONTEXT_CEILING": "100000",
                    "SCIRESEARCH_SENTINEL_STATE": str(state_file),
                },
            )
            self.assertEqual(res_warn.returncode, 0)
            warn_ctx = json.loads(res_warn.stdout)["hookSpecificOutput"]["additionalContext"]
            self.assertIn("Context Sentinel:", warn_ctx)
            self.assertIn("peer-review-redteam", warn_ctx)

            _write_tx(90_000)
            res_crit = _run_hook(
                "context_sentinel",
                {"session_id": "s1", "cwd": str(tmp_dir), "transcript_path": str(tx), "prompt": "Continue"},
                env_extra={
                    "SCIRESEARCH_CONTEXT_CEILING": "100000",
                    "SCIRESEARCH_SENTINEL_STATE": str(state_file),
                },
            )
            crit_ctx = json.loads(res_crit.stdout)["hookSpecificOutput"]["additionalContext"]
            self.assertIn("CRITICAL", crit_ctx)

            _write_tx(20_000)
            res_reset = _run_hook(
                "context_sentinel",
                {"session_id": "s1", "cwd": str(tmp_dir), "transcript_path": str(tx), "prompt": "Continue"},
                env_extra={
                    "SCIRESEARCH_CONTEXT_CEILING": "100000",
                    "SCIRESEARCH_SENTINEL_STATE": str(state_file),
                },
            )
            self.assertEqual(res_reset.stdout.strip(), "")


if __name__ == "__main__":
    unittest.main()
