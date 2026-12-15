"""Portable release hygiene scanner, AST-invariant comment cleaner, and SHA lock verifier."""

from __future__ import annotations

import argparse
import ast
import hashlib
import io
import json
import os
import py_compile
import re
import sys
import tempfile
import tokenize
import tomllib
from pathlib import Path
from typing import Any

JUNK_DIRS = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"}
JUNK_SUFFIXES = {".pyc", ".pyo", ".nbc", ".nbi"}
DECORATIVE_BANNER_RE = re.compile(r"(={8,}|-{8,})")
TODO_RE = re.compile(r"\b(TODO|FIXME|HACK|XXX)\b")
HARDCODED_PATH_STR_RE = re.compile(r"^(?:[A-Za-z]:[/\\]|/(?:Users|home|root|opt|var)/)")
PRESERVE_DIRECTIVE_RE = re.compile(
    r"^#\s*(?:!|-\*-.*coding:|type:\s*ignore|noqa\b|pragma:\s*no\s*cover|fail-open:)",
    re.IGNORECASE,
)

GENERIC_USER_PATH_PATTERNS = [
    r"[A-Za-z]:\\" + "Users" + r"\\[^\\\s\"']+",
    r"[A-Za-z]:/" + "Users" + r"/[^/\s\"']+",
    r"/" + "Users" + r"/[^/\s\"']+",
    r"/" + "home" + r"/[^/\s\"']+",
]

GENERIC_SECRET_PATTERNS = [
    r"sk-[A-Za-z0-9]{20,}",
    r"ghp_[A-Za-z0-9]{20,}",
    r"AKIA[0-9A-Z]{16}",
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
]

GENERIC_AI_SLOP_PATTERNS = [
    r"\bdelve\b",
    r"\btapestry\b",
    r"\bgame-changer\b",
    r"\brevolutionary\b",
    r"\bseamless\b",
    r"\bzero-friction\b",
]


def compute_file_sha256(path: Path) -> str:
    """Compute SHA-256 hex digest of a file without modifying it."""
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _strip_docstrings(tree: ast.AST) -> ast.AST:
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and (
            node.body
            and isinstance(node.body[0], ast.Expr)
            and isinstance(node.body[0].value, ast.Constant)
            and isinstance(node.body[0].value.value, str)
        ):
            node.body = node.body[1:]
    return tree


def compute_ast_hash(source: str) -> str:
    """Compute SHA-256 of normalized AST (docstrings stripped) to prove logic invariance."""
    tree = ast.parse(source)
    stripped = _strip_docstrings(tree)
    return hashlib.sha256(ast.dump(stripped, include_attributes=False).encode("utf-8")).hexdigest()


def strip_decorative_comments(src_path: Path, dst_path: Path) -> tuple[str, str]:
    """Remove decorative banner and draft TODO comments while proving AST SHA-256 invariance."""
    source = src_path.read_text(encoding="utf-8")
    before_ast = compute_ast_hash(source)
    lines = source.splitlines(keepends=True)
    remove_lines: set[int] = set()

    for tok in tokenize.generate_tokens(io.StringIO(source).readline):
        if tok.type != tokenize.COMMENT:
            continue
        comment_text = tok.string
        if PRESERVE_DIRECTIVE_RE.match(comment_text):
            continue
        if DECORATIVE_BANNER_RE.search(comment_text) or TODO_RE.search(comment_text):
            lineno = tok.start[0]
            line_text = lines[lineno - 1]
            prefix = line_text[: tok.start[1]]
            if not prefix.strip():
                remove_lines.add(lineno)
            else:
                newline = "\n" if line_text.endswith("\n") else ""
                lines[lineno - 1] = prefix.rstrip() + newline

    cleaned = "".join(ln for idx, ln in enumerate(lines, start=1) if idx not in remove_lines)
    after_ast = compute_ast_hash(cleaned)
    if before_ast != after_ast:
        raise RuntimeError(f"AST invariance failed: {before_ast} != {after_ast}")

    dst_path.parent.mkdir(parents=True, exist_ok=True)
    dst_path.write_text(cleaned, encoding="utf-8", newline="\n")
    return before_ast, after_ast


def _load_extra_patterns(config_path: Path | None) -> tuple[list[str], list[str], list[str]]:
    if config_path is None:
        return [], [], []
    with config_path.open("rb") as f:
        data = tomllib.load(f)
    forbidden = data.get("forbidden_patterns") or {}
    return (
        list(forbidden.get("personal_paths", [])) + list(forbidden.get("internal_terms", [])),
        list(forbidden.get("secrets", [])),
        list(forbidden.get("ai_slop_phrases", [])),
    )


def scan_repository(target_repo: Path, config_path: Path | None = None) -> list[str]:
    """Scan a repository for user paths, secrets, junk files, slop, and AST anti-patterns."""
    extra_leak, extra_secrets, extra_slop = _load_extra_patterns(config_path)
    leak_res = [re.compile(p, re.IGNORECASE) for p in [*GENERIC_USER_PATH_PATTERNS, *extra_leak]]
    secret_res = [re.compile(p) for p in [*GENERIC_SECRET_PATTERNS, *extra_secrets]]
    slop_res = [re.compile(p, re.IGNORECASE) for p in [*GENERIC_AI_SLOP_PATTERNS, *extra_slop]]

    findings: list[str] = []
    for root, dirnames, filenames in os.walk(target_repo):
        root_path = Path(root)
        kept: list[str] = []
        for d in sorted(dirnames):
            if d in {".git", ".venv"} or d.endswith(".egg-info"):
                continue
            if d in JUNK_DIRS:
                findings.append(f"Junk directory: {(root_path / d).relative_to(target_repo).as_posix()}")
                continue
            kept.append(d)
        dirnames[:] = kept

        for fname in sorted(filenames):
            fpath = root_path / fname
            rel = fpath.relative_to(target_repo).as_posix()
            if fpath.suffix.lower() in JUNK_SUFFIXES or ".bak" in fname.lower() or fname == ".env":
                findings.append(f"Forbidden file: {rel}")
                continue

            try:
                text = fpath.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue

            is_hygiene_test = rel == "tests/test_release_hygiene.py"
            if not is_hygiene_test:
                for lineno, line in enumerate(text.splitlines(), start=1):
                    for rx in leak_res:
                        if rx.search(line):
                            findings.append(f"Path/term leak in {rel}:{lineno} ({rx.pattern})")
                    for rx in secret_res:
                        if rx.search(line):
                            findings.append(f"Secret leak in {rel}:{lineno} ({rx.pattern})")

            if fpath.suffix.lower() == ".py":
                try:
                    with tempfile.TemporaryDirectory() as pyc_tmp:
                        py_compile.compile(str(fpath), cfile=str(Path(pyc_tmp) / "check.pyc"), doraise=True)
                    tree = ast.parse(text)
                except (py_compile.PyCompileError, SyntaxError) as exc:
                    findings.append(f"Syntax error in {rel}: {exc}")
                    continue

                lines = text.splitlines()
                for tok in tokenize.generate_tokens(io.StringIO(text).readline):
                    if tok.type != tokenize.COMMENT:
                        continue
                    if DECORATIVE_BANNER_RE.search(tok.string) and not is_hygiene_test:
                        findings.append(f"Decorative banner comment in {rel}:{tok.start[0]}")
                    if TODO_RE.search(tok.string) and not is_hygiene_test:
                        findings.append(f"Draft TODO comment in {rel}:{tok.start[0]}")
                    if not is_hygiene_test:
                        for rx in slop_res:
                            if rx.search(tok.string):
                                findings.append(f"AI-slop phrase in comment {rel}:{tok.start[0]}")

                for node in ast.walk(tree):
                    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                        if (
                            node.func.attr in {"insert", "append"}
                            and isinstance(node.func.value, ast.Attribute)
                            and isinstance(node.func.value.value, ast.Name)
                            and node.func.value.value.id == "sys"
                            and node.func.value.attr == "path"
                        ):
                            for arg in node.args:
                                if (
                                    isinstance(arg, ast.Constant)
                                    and isinstance(arg.value, str)
                                    and HARDCODED_PATH_STR_RE.match(arg.value)
                                ):
                                    findings.append(f"Hardcoded sys.path in {rel}:{node.lineno}")
                    elif isinstance(node, ast.ExceptHandler):
                        if node.type is None:
                            findings.append(f"Bare except in {rel}:{node.lineno}")
                        elif (
                            isinstance(node.type, ast.Name)
                            and node.type.id == "Exception"
                            and len(node.body) == 1
                            and isinstance(node.body[0], ast.Pass)
                        ):
                            line_txt = lines[node.lineno - 1] if 0 < node.lineno <= len(lines) else ""
                            if "# fail-open: hook entrypoint" not in line_txt:
                                findings.append(f"Silent except Exception: pass in {rel}:{node.lineno}")
            elif fname in {"README.md", "README.pt-BR.md"} or rel.startswith("skills/"):
                for lineno, line in enumerate(text.splitlines(), start=1):
                    for rx in slop_res:
                        if rx.search(line):
                            findings.append(f"AI-slop phrase in docs {rel}:{lineno}")

    return findings


def verify_lockfile(lockfile_path: Path, root_dir: Path) -> list[str]:
    """Verify every recorded file in a SHA-256 lockfile matches disk bytes."""
    data: dict[str, Any] = json.loads(lockfile_path.read_text(encoding="utf-8"))
    mismatches: list[str] = []
    for section in ("source_files", "protected_files"):
        mapping = data.get(section) or {}
        for rel, expected in mapping.items():
            fpath = root_dir / rel
            if not fpath.is_file():
                mismatches.append(f"MISSING ({section}): {rel}")
                continue
            actual = compute_file_sha256(fpath)
            if actual != expected:
                mismatches.append(f"MODIFIED ({section}): {rel}")
    return mismatches


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Portable release hygiene and SHA verification CLI.")
    parser.add_argument("--verify", action="store_true", help="Verify repository hygiene")
    parser.add_argument("--target", default=".", help="Repository directory to scan")
    parser.add_argument("--config", default=None, help="Optional TOML file with custom denylists")
    parser.add_argument("--lockfile", default=None, help="Optional sha_lock.json to verify")
    parser.add_argument("--strip-comments", metavar="SRC", help="Strip decorative/TODO comments from SRC")
    parser.add_argument("--out", default=None, help="Output file for --strip-comments")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.strip_comments:
        if not args.out:
            print("[ERROR] --out is required with --strip-comments", file=sys.stderr)
            return 2
        before, after = strip_decorative_comments(Path(args.strip_comments), Path(args.out))
        print(f"[STRIP OK] AST SHA-256 unchanged: {before} == {after}")
        return 0

    if args.verify:
        target = Path(args.target).resolve()
        cfg = Path(args.config).resolve() if args.config else None
        findings = scan_repository(target, config_path=cfg)
        if args.lockfile:
            findings.extend(verify_lockfile(Path(args.lockfile).resolve(), target))
        if findings:
            for item in findings:
                print(f"[HYGIENE FAIL] {item}", file=sys.stderr)
            return 1
        print(f"[HYGIENE PASS] {target} passed all checks (0 findings).")
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
