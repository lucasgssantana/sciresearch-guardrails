"""Unit tests for release_hygiene scanner, AST invariance, and lockfile checks."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from sciresearch_guardrails.release_hygiene import (
    compute_ast_hash,
    compute_file_sha256,
    scan_repository,
    strip_decorative_comments,
    verify_lockfile,
)


class ReleaseHygieneTests(unittest.TestCase):
    def test_scan_detects_leaks_slop_and_banners(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            bad_py = repo / "leaky.py"
            banner = "#" + " " + "=" * 12
            user_path = "/home/" + "alice/private"
            secret = "sk-" + "A" * 24
            slop = "delve"
            bad_py.write_text(
                f'{banner}\n# Note: we will {slop} into data\nPATH = "{user_path}"\nKEY = "{secret}"\n',
                encoding="utf-8",
            )
            findings = scan_repository(repo)
            joined = "\n".join(findings)
            self.assertIn("Path/term leak", joined)
            self.assertIn("Secret leak", joined)
            self.assertIn("Decorative banner", joined)
            self.assertIn("AI-slop phrase", joined)

    def test_strip_decorative_comments_preserves_ast_sha(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            src = tmp_dir / "orig.py"
            dst = tmp_dir / "clean.py"
            banner = "#" + " " + "=" * 12
            todo_kw = "TO" + "DO"
            src.write_text(
                f"{banner}\n"
                "def add(x: int, y: int) -> int:\n"
                '    """Add two integers."""\n'
                f"    # {todo_kw}: remove draft note\n"
                "    return x + y  # type: ignore\n",
                encoding="utf-8",
            )
            before, after = strip_decorative_comments(src, dst)
            self.assertEqual(before, after)
            self.assertEqual(compute_ast_hash(src.read_text(encoding="utf-8")), after)
            cleaned_txt = dst.read_text(encoding="utf-8")
            self.assertNotIn("=" * 10, cleaned_txt)
            self.assertNotIn(todo_kw, cleaned_txt)
            self.assertIn("# type: ignore", cleaned_txt)

    def test_verify_lockfile_catches_one_byte_change(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            protected = tmp_dir / "ademp_sim.py"
            protected.write_text("SEED = 42\n", encoding="utf-8")
            lock = tmp_dir / "sha_lock.json"
            lock.write_text(
                json.dumps(
                    {
                        "source_files": {},
                        "protected_files": {"ademp_sim.py": compute_file_sha256(protected)},
                    }
                ),
                encoding="utf-8",
            )
            self.assertEqual(verify_lockfile(lock, tmp_dir), [])

            protected.write_text("SEED = 43\n", encoding="utf-8")
            mismatches = verify_lockfile(lock, tmp_dir)
            self.assertEqual(len(mismatches), 1)
            self.assertIn("MODIFIED", mismatches[0])


if __name__ == "__main__":
    unittest.main()
