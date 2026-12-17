"""Polling document gate operator compatible with WSL2 mounts and native filesystems.

Scans docs/01_Rascunhos_IN without relying on kernel inotify events, computes SHA-256
fingerprints, and appends deterministic DOC_VALIDATED records to logs/audit_trail.jsonl.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

from sciresearch_guardrails.orchestration.project_isolation import (
    append_audit_event,
    compute_sha256,
)

ALLOWED_EXTENSIONS = {".md", ".txt", ".docx", ".pdf", ".tex", ".csv", ".json"}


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
        if rec.get("event") == "DOC_VALIDATED" and rec.get("target") and rec.get("sha256"):
            seen.add((str(rec["target"]), str(rec["sha256"])))
    return seen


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

        record = append_audit_event(
            project_dir=project_dir,
            event_type="DOC_VALIDATED",
            target_path=rel_target,
            sha256_hex=digest,
            details={"size_bytes": candidate.stat().st_size},
        )
        seen.add((rel_target, digest))
        emitted.append(record)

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
        print(json.dumps({"validated": len(emitted), "records": emitted}, ensure_ascii=False))
        return 0

    try:
        watch_loop(args.project_dir, interval_seconds=args.interval)
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
