"""Portable PreCompact and SessionStart hook writing a <1.5 KB privacy-safe disk snapshot."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

TRACKED_EXTS = {".csv", ".parquet", ".docx", ".png", ".md", ".py", ".r"}
SKIP_DIRS = {".git", ".venv", ".claude", "node_modules", "__pycache__"}
MAX_STATE_BYTES = 1480


def _read_stdin_event() -> dict[str, object]:
    try:
        if sys.stdin.isatty():
            return {}
        raw = sys.stdin.read()
        if not raw.strip():
            return {}
        loaded = json.loads(raw)
        return loaded if isinstance(loaded, dict) else {}
    except (OSError, json.JSONDecodeError, ValueError):
        return {}


def _git_snapshot(cwd: Path) -> tuple[str | None, list[str]]:
    try:
        br = subprocess.run(
            ["git", "branch", "--show-current"],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=2.0,
            check=False,
        )
        if br.returncode != 0:
            return None, []
        branch = br.stdout.strip() or "(detached)"
        st = subprocess.run(
            ["git", "status", "--short"],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=2.0,
            check=False,
        )
        lines = [ln.rstrip() for ln in st.stdout.splitlines() if ln.strip()][:15]
        return branch, lines
    except (OSError, subprocess.SubprocessError):
        return None, []


def _count_csv_lines_only(csv_path: Path) -> int | None:
    """Count newline bytes without decoding or exposing cell contents."""
    try:
        cnt = 0
        with csv_path.open("rb") as f:
            while True:
                chunk = f.read(65536)
                if not chunk:
                    break
                cnt += chunk.count(b"\n")
        if cnt == 0 and csv_path.stat().st_size > 0:
            return 1
        return cnt
    except OSError:
        return None


def _scan_recent_artifacts(
    cwd: Path,
    max_depth: int = 3,
    max_age_sec: int = 86400,
    limit: int = 12,
) -> list[tuple[float, Path, int]]:
    now = time.time()
    found: list[tuple[float, Path, int]] = []
    root_parts = len(cwd.resolve().parts)

    for dirpath, dirnames, filenames in os.walk(cwd):
        cur = Path(dirpath)
        depth = len(cur.resolve().parts) - root_parts
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".cache_")]
        if depth >= max_depth:
            dirnames[:] = []

        for fn in filenames:
            p = cur / fn
            if p.suffix.lower() not in TRACKED_EXTS:
                continue
            try:
                st = p.stat()
            except OSError:
                continue
            if now - st.st_mtime <= max_age_sec:
                found.append((st.st_mtime, p, st.st_size))

    found.sort(key=lambda item: item[0], reverse=True)
    return found[:limit]


def write_live_state(cwd: Path) -> int:
    """Write a compact (<1.5 KB) disk snapshot to .claude/LIVE_STATE.md."""
    branch, git_lines = _git_snapshot(cwd)
    artifacts = _scan_recent_artifacts(cwd)

    ts_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    lines: list[str] = [
        f"# LIVE_STATE (Post-Compact Disk Snapshot - {ts_str})",
        f"- Workspace: `{cwd.as_posix()}`",
    ]
    if branch is not None:
        lines.append(f"- Git branch: `{branch}` | pending changes: {len(git_lines)}")
        for gl in git_lines[:8]:
            lines.append(f"  - `{gl}`")

    lines.append("- Recent artifacts on disk (last 24h):")
    if artifacts:
        for mtime, p, size in artifacts:
            rel = p.relative_to(cwd).as_posix()
            kb = size / 1024.0
            mtime_hm = datetime.fromtimestamp(mtime).strftime("%H:%M")
            if p.suffix.lower() == ".csv":
                n_ln = _count_csv_lines_only(p)
                extra = f", {n_ln} lines" if n_ln is not None else ""
                lines.append(f"  - `{rel}` ({kb:.1f} KB{extra}, {mtime_hm})")
            else:
                lines.append(f"  - `{rel}` ({kb:.1f} KB, {mtime_hm})")
    else:
        lines.append("  - No recent artifacts found in the last 24h.")

    footer = (
        "\n> **Resume rule:** Do not recompute analyses whose CSV outputs above already exist on disk; "
        "resume from verified files.\n"
    )
    content = "\n".join(lines).rstrip() + "\n" + footer
    encoded = content.encode("utf-8")
    if len(encoded) > MAX_STATE_BYTES:
        budget = MAX_STATE_BYTES - len(footer.encode("utf-8")) - 4
        body_cut = (
            content.encode("utf-8")[: max(200, budget)].decode("utf-8", errors="ignore").rsplit("\n", 1)[0]
        )
        content = body_cut + "\n" + footer

    out_path = cwd / ".claude" / "LIVE_STATE.md"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(content, encoding="utf-8", newline="\n")
    return 0


def emit_live_state(cwd: Path) -> int:
    """Print cached .claude/LIVE_STATE.md on SessionStart if recent (<7 days)."""
    state_path = cwd / ".claude" / "LIVE_STATE.md"
    if not state_path.is_file():
        return 0
    try:
        if time.time() - state_path.stat().st_mtime > 7 * 86400:
            return 0
        txt = state_path.read_text(encoding="utf-8", errors="replace").strip()
        if txt:
            sys.stdout.write(txt + "\n")
            sys.stdout.flush()
    except OSError:
        return 0
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="PreCompact/SessionStart hook for LIVE_STATE.md.")
    parser.add_argument("--mode", choices=["precompact", "sessionstart"], default=None)
    parser.add_argument("--cwd", default=None, help="Optional workspace path override")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    event = _read_stdin_event()
    mode = args.mode
    if not mode:
        ev_name = str(event.get("hook_event_name", "")).lower()
        if "precompact" in ev_name:
            mode = "precompact"
        elif "sessionstart" in ev_name:
            mode = "sessionstart"
        else:
            return 0

    cwd_str = args.cwd or str(event.get("cwd") or os.getcwd())
    cwd = Path(cwd_str).resolve()
    if not cwd.is_dir():
        return 0

    if mode == "precompact":
        return write_live_state(cwd)
    return emit_live_state(cwd)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:  # fail-open: hook entrypoint
        sys.exit(0)
