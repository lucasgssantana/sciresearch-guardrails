"""Polling document gate operator compatible with WSL2 mounts and native filesystems.

Scans docs/01_Rascunhos_IN without relying on kernel inotify events, computes SHA-256
fingerprints, performs deterministic structural validation per file type, and appends
DOC_DETECTED, DOC_STRUCTURE_VALIDATED, or DOC_REJECTED records to logs/audit_trail.jsonl.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
import time
import zipfile
from pathlib import Path
from typing import Any

from lxml import etree

from sciresearch_guardrails.orchestration.project_isolation import (
    append_audit_event,
    compute_sha256,
)

ALLOWED_EXTENSIONS = {".md", ".txt", ".docx", ".pdf", ".tex", ".csv", ".json"}

DOC_DETECTED = "DOC_DETECTED"
DOC_STRUCTURE_VALIDATED = "DOC_STRUCTURE_VALIDATED"
DOC_REJECTED = "DOC_REJECTED"
_TERMINAL_EVENTS = {DOC_STRUCTURE_VALIDATED, DOC_REJECTED, "DOC_VALIDATED"}


def _load_recorded_hashes(audit_log: Path) -> set[tuple[str, str]]:
    seen: set[tuple[str, str]] = set()
    if not audit_log.exists():
        return seen
    for raw in audit_log.read_text(encoding="utf-8", errors="replace").splitlines():
        raw = raw.strip()
        if not raw:
            continue
        try:
            rec = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if rec.get("event") in _TERMINAL_EVENTS and rec.get("target") and rec.get("sha256"):
            seen.add((str(rec["target"]), str(rec["sha256"])))
    return seen


def validate_document_structure(path: Path) -> tuple[bool, str, dict[str, Any]]:
    """Deterministically validate file structure without external LLM or heavy parser dependencies."""
    size_bytes = path.stat().st_size
    ext = path.suffix.lower()
    meta: dict[str, Any] = {"size_bytes": size_bytes, "extension": ext}

    if size_bytes == 0:
        return False, "empty_file", meta

    if ext == ".docx":
        try:
            with zipfile.ZipFile(path, "r") as zf:
                names = zf.namelist()
                if "word/document.xml" not in names:
                    return False, "invalid_docx_missing_document_xml", meta
                parser = etree.XMLParser(resolve_entities=False, no_network=True)
                etree.fromstring(zf.read("word/document.xml"), parser=parser)
        except (zipfile.BadZipFile, KeyError, OSError, etree.XMLSyntaxError) as exc:
            return False, f"invalid_docx_structure:{type(exc).__name__}", meta
        return True, "ok", meta

    if ext == ".pdf":
        try:
            raw = path.read_bytes()
        except OSError as exc:
            return False, f"unreadable_file:{type(exc).__name__}", meta
        if not raw.startswith(b"%PDF-") or b"%%EOF" not in raw[-2048:]:
            return False, "invalid_pdf_structure", meta
        return True, "ok", meta

    if ext == ".json":
        try:
            text = path.read_text(encoding="utf-8-sig")
            json.loads(text)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            return False, f"invalid_json_structure:{type(exc).__name__}", meta
        return True, "ok", meta

    if ext == ".csv":
        try:
            raw = path.read_bytes()
        except OSError as exc:
            return False, f"unreadable_file:{type(exc).__name__}", meta
        if b"\x00" in raw:
            return False, "invalid_csv_binary_nul", meta
        try:
            text = raw.decode("utf-8-sig")
            rows = list(csv.reader(text.splitlines()))
        except (UnicodeDecodeError, csv.Error) as exc:
            return False, f"invalid_csv_structure:{type(exc).__name__}", meta
        non_empty_rows = [r for r in rows if any(cell.strip() for cell in r)]
        if not non_empty_rows:
            return False, "empty_csv_content", meta
        meta["columns"] = len(non_empty_rows[0])
        meta["rows"] = max(len(non_empty_rows) - 1, 0)
        return True, "ok", meta

    # Text-based formats: .md, .txt, .tex
    try:
        raw = path.read_bytes()
    except OSError as exc:
        return False, f"unreadable_file:{type(exc).__name__}", meta
    if b"\x00" in raw:
        return False, "invalid_text_binary_nul", meta
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        return False, f"invalid_text_encoding:{type(exc).__name__}", meta
    if not text.strip():
        return False, "empty_text_content", meta
    return True, "ok", meta


def scan_once(project_dir: Path) -> list[dict[str, Any]]:
    """Run one deterministic polling pass over docs/01_Rascunhos_IN."""
    inbox = project_dir / "docs" / "01_Rascunhos_IN"
    if not inbox.is_dir():
        return []

    audit_log = project_dir / "logs" / "audit_trail.jsonl"
    seen = _load_recorded_hashes(audit_log)
    emitted: list[dict[str, Any]] = []

    for candidate in sorted(inbox.iterdir()):
        if not candidate.is_file():
            continue
        if candidate.name.startswith(".") or candidate.name.startswith("~$"):
            continue
        if candidate.suffix.lower() not in ALLOWED_EXTENSIONS:
            continue

        rel_target = candidate.relative_to(project_dir).as_posix()
        digest = compute_sha256(candidate)
        if (rel_target, digest) in seen:
            continue

        size_bytes = candidate.stat().st_size
        detected_rec = append_audit_event(
            project_dir=project_dir,
            event_type=DOC_DETECTED,
            target_path=rel_target,
            sha256_hex=digest,
            details={"size_bytes": size_bytes, "extension": candidate.suffix.lower()},
        )
        emitted.append(detected_rec)

        is_valid, reason, meta = validate_document_structure(candidate)
        if is_valid:
            terminal_rec = append_audit_event(
                project_dir=project_dir,
                event_type=DOC_STRUCTURE_VALIDATED,
                target_path=rel_target,
                sha256_hex=digest,
                details={**meta, "structure_check": "ok"},
            )
        else:
            terminal_rec = append_audit_event(
                project_dir=project_dir,
                event_type=DOC_REJECTED,
                target_path=rel_target,
                sha256_hex=digest,
                details={**meta, "reason": reason},
            )

        seen.add((rel_target, digest))
        emitted.append(terminal_rec)

    return emitted


def watch_loop(project_dir: Path, interval_seconds: float = 5.0) -> None:
    """Continuously poll docs/01_Rascunhos_IN at a fixed interval."""
    while True:
        emitted = scan_once(project_dir)
        for rec in emitted:
            print(json.dumps(rec, ensure_ascii=False), flush=True)
        time.sleep(interval_seconds)


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for sciresearch-docs-operator."""
    parser = argparse.ArgumentParser(
        prog="sciresearch-docs-operator",
        description="Polling document gate operator for isolated research projects.",
    )
    parser.add_argument("--project-dir", type=Path, required=True)
    parser.add_argument("--interval", type=float, default=5.0)
    parser.add_argument("--once", action="store_true", help="Run a single scan pass and exit.")
    args = parser.parse_args(argv)

    if args.once:
        emitted = scan_once(args.project_dir)
        validated = sum(1 for r in emitted if r.get("event") == DOC_STRUCTURE_VALIDATED)
        rejected = sum(1 for r in emitted if r.get("event") == DOC_REJECTED)
        print(
            json.dumps(
                {"validated": validated, "rejected": rejected, "records": emitted},
                ensure_ascii=False,
            )
        )
        return 0

    try:
        watch_loop(args.project_dir, interval_seconds=args.interval)
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
