"""Deterministic project isolation, locked metrics integrity, and Pre-flight Gate."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import stat
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

DEFAULT_HANDOFF_TOKEN_THRESHOLD = 105_000

PROJECT_SUBDIRS = (
    "docs/01_Rascunhos_IN",
    "docs/02_Revisao_GATE",
    "docs/03_Limpos_OUT",
    "stats",
    "logs",
    ".archive",
)


def compute_sha256(file_path: Path) -> str:
    """Compute the SHA-256 hex digest of a file."""
    digest = hashlib.sha256()
    with file_path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def append_audit_event(
    project_dir: Path,
    event_type: str,
    target_path: str,
    sha256_hex: str | None = None,
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Append a zero-PII audit event to logs/audit_trail.jsonl."""
    log_path = project_dir / "logs" / "audit_trail.jsonl"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    record: dict[str, Any] = {
        "ts_utc": datetime.now(UTC).isoformat(),
        "event": event_type,
        "target": target_path,
        "sha256": sha256_hex,
        "details": details or {},
    }
    with log_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


def init_project(
    base_dir: Path,
    project_id: str,
    blind_reviewer: str = "closed-redteam-alt",
    enforcement_mode: str = "STRICT",
    handoff_token_threshold: int = DEFAULT_HANDOFF_TOKEN_THRESHOLD,
) -> Path:
    """Initialize an isolated project workspace with manifest, state lock, and document funnel."""
    safe_id = project_id.strip()
    if not safe_id or "/" in safe_id or "\\" in safe_id or ".." in safe_id:
        raise ValueError(f"Invalid project_id: {project_id!r}")

    project_dir = base_dir / safe_id
    for rel_sub in PROJECT_SUBDIRS:
        (project_dir / rel_sub).mkdir(parents=True, exist_ok=True)

    manifest_path = project_dir / "PROJECT_MANIFEST.yaml"
    if not manifest_path.exists():
        manifest_data: dict[str, Any] = {
            "project_id": safe_id,
            "enforcement_mode": enforcement_mode.upper(),
            "blind_reviewer": blind_reviewer,
            "handoff_token_threshold": handoff_token_threshold,
            "created_utc": datetime.now(UTC).isoformat(),
        }
        manifest_path.write_text(
            yaml.safe_dump(manifest_data, sort_keys=False),
            encoding="utf-8",
        )

    state_lock_path = project_dir / "STATE_LOCK.json"
    if not state_lock_path.exists():
        state_data: dict[str, Any] = {
            "project_id": safe_id,
            "enforcement_mode": enforcement_mode.upper(),
            "locked_metrics_sha256": None,
            "updated_utc": datetime.now(UTC).isoformat(),
        }
        state_lock_path.write_text(
            json.dumps(state_data, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    handoff_path = project_dir / "HANDOFF_STATE.md"
    if not handoff_path.exists():
        handoff_path.write_text(
            f"# HANDOFF_STATE ({safe_id})\n\n"
            f"- Handoff threshold: {handoff_token_threshold} tokens\n"
            "- Status: INITIALIZED\n",
            encoding="utf-8",
        )

    append_audit_event(
        project_dir=project_dir,
        event_type="PROJECT_INITIALIZED",
        target_path="PROJECT_MANIFEST.yaml",
        sha256_hex=compute_sha256(manifest_path),
        details={"enforcement_mode": enforcement_mode.upper()},
    )
    return project_dir


def lock_metrics_file(project_dir: Path, metrics_data: dict[str, Any]) -> str:
    """Write stats/locked_metrics.json, set read-only permissions, and record SHA-256 in STATE_LOCK.json."""
    metrics_path = project_dir / "stats" / "locked_metrics.json"
    metrics_path.parent.mkdir(parents=True, exist_ok=True)

    if metrics_path.exists():
        os.chmod(metrics_path, stat.S_IRUSR | stat.S_IWUSR)

    metrics_path.write_text(
        json.dumps(metrics_data, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    os.chmod(metrics_path, stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)

    digest = compute_sha256(metrics_path)
    state_lock_path = project_dir / "STATE_LOCK.json"
    state_data: dict[str, Any] = {}
    if state_lock_path.exists():
        state_data = json.loads(state_lock_path.read_text(encoding="utf-8"))
    state_data["locked_metrics_sha256"] = digest
    state_data["updated_utc"] = datetime.now(UTC).isoformat()
    state_lock_path.write_text(
        json.dumps(state_data, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    append_audit_event(
        project_dir=project_dir,
        event_type="METRICS_LOCKED",
        target_path="stats/locked_metrics.json",
        sha256_hex=digest,
    )
    return digest


def verify_locked_metrics(project_dir: Path) -> tuple[bool, str]:
    """Verify stats/locked_metrics.json integrity against STATE_LOCK.json."""
    state_lock_path = project_dir / "STATE_LOCK.json"
    metrics_path = project_dir / "stats" / "locked_metrics.json"
    if not state_lock_path.exists():
        return False, "missing_state_lock"

    state_data: dict[str, Any] = json.loads(state_lock_path.read_text(encoding="utf-8"))
    expected = state_data.get("locked_metrics_sha256")
    if expected is None:
        return True, "no_locked_metrics_registered"
    if not metrics_path.exists():
        return False, "missing_locked_metrics_file"

    actual = compute_sha256(metrics_path)
    if actual != expected:
        return False, f"sha256_mismatch:expected={expected}:actual={actual}"
    return True, "ok"


def preflight_gate(
    project_dir: Path,
    token_count: int = 0,
    token_threshold: int | None = None,
) -> dict[str, Any]:
    """Run deterministic Pre-flight Gate before an agent execution turn."""
    issues: list[str] = []
    manifest_path = project_dir / "PROJECT_MANIFEST.yaml"
    state_lock_path = project_dir / "STATE_LOCK.json"

    effective_threshold = token_threshold or DEFAULT_HANDOFF_TOKEN_THRESHOLD
    enforcement_mode = "STRICT"

    if not manifest_path.exists():
        issues.append("missing_project_manifest")
    else:
        manifest_raw = yaml.safe_load(manifest_path.read_text(encoding="utf-8")) or {}
        if isinstance(manifest_raw, dict):
            enforcement_mode = str(manifest_raw.get("enforcement_mode", "STRICT")).upper()
            if token_threshold is None and "handoff_token_threshold" in manifest_raw:
                effective_threshold = int(manifest_raw["handoff_token_threshold"])

    if not state_lock_path.exists():
        issues.append("missing_state_lock")

    for rel_sub in PROJECT_SUBDIRS:
        if not (project_dir / rel_sub).is_dir():
            issues.append(f"missing_dir:{rel_sub}")

    metrics_ok, metrics_reason = verify_locked_metrics(project_dir)
    if not metrics_ok:
        issues.append(metrics_reason)

    handoff_required = token_count >= effective_threshold
    status = "PASS" if not issues else "FAILED"

    return {
        "status": status,
        "enforcement_mode": enforcement_mode,
        "handoff_required": handoff_required,
        "token_count": token_count,
        "token_threshold": effective_threshold,
        "issues": issues,
    }


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for sciresearch-orchestrate."""
    parser = argparse.ArgumentParser(
        prog="sciresearch-orchestrate",
        description="Deterministic project isolation and Pre-flight Gate CLI.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init", help="Initialize an isolated project directory.")
    p_init.add_argument("--base-dir", type=Path, required=True)
    p_init.add_argument("--project-id", required=True)
    p_init.add_argument("--blind-reviewer", default="closed-redteam-alt")
    p_init.add_argument("--enforcement-mode", default="STRICT")

    p_pre = sub.add_parser("preflight", help="Run Pre-flight Gate on a project directory.")
    p_pre.add_argument("--project-dir", type=Path, required=True)
    p_pre.add_argument("--token-count", type=int, default=0)

    p_ver = sub.add_parser("verify-metrics", help="Verify locked_metrics.json SHA-256.")
    p_ver.add_argument("--project-dir", type=Path, required=True)

    args = parser.parse_args(argv)

    if args.command == "init":
        created = init_project(
            base_dir=args.base_dir,
            project_id=args.project_id,
            blind_reviewer=args.blind_reviewer,
            enforcement_mode=args.enforcement_mode,
        )
        print(json.dumps({"status": "INITIALIZED", "project_dir": str(created)}))
        return 0

    if args.command == "preflight":
        result = preflight_gate(project_dir=args.project_dir, token_count=args.token_count)
        print(json.dumps(result, ensure_ascii=False))
        return 0 if result["status"] == "PASS" else 1

    if args.command == "verify-metrics":
        ok, reason = verify_locked_metrics(project_dir=args.project_dir)
        print(json.dumps({"ok": ok, "reason": reason}, ensure_ascii=False))
        return 0 if ok else 1

    return 2


if __name__ == "__main__":
    sys.exit(main())
