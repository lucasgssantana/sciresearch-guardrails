"""Portable UserPromptSubmit hook for context window warnings (70%/85%) and skill routing."""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import time
import unicodedata
from pathlib import Path
from typing import Any

from sciresearch_guardrails.hooks.live_state import write_live_state

WARN_PCT = 70.0
CRIT_PCT = 85.0
RESET_PCT = 50.0
STATE_TTL_SEC = 7 * 86400
DEFAULT_CEILING_TOKENS = 180_000
TAIL_INITIAL_BYTES = 262_144
TAIL_MAX_BYTES = 2_097_152

BYPASS_CMD_RE = re.compile(r"^/(?:clear|compact)(?:\s|$)", re.IGNORECASE)

SKILL_RULES: list[tuple[str, re.Pattern[str]]] = [
    (
        "peer-review-redteam",
        re.compile(
            r"\b(reviewer\s*2|red[\s-]*team(?:ing)?|peer\s+review\s+simulation|"
            r"revisor\s*2|parecer\s+rigoroso)\b"
        ),
    ),
    (
        "literature-audit-prisma",
        re.compile(
            r"\b(prisma(?:\s*2020)?|systematic\s+review|scoping\s+review|"
            r"revisao\s+sistematica|string\s+de\s+busca)\b"
        ),
    ),
    (
        "academic-writing-q1",
        re.compile(
            r"\b(q1\s+manuscript|imrad\s+format|polish\s+manuscript|anti[\s-]*ai[\s-]*slop|"
            r"padrao\s+q1|formato\s+imrad)\b"
        ),
    ),
]


def _state_file_path() -> Path:
    custom = os.environ.get("SCIRESEARCH_SENTINEL_STATE", "").strip()
    if custom:
        return Path(custom)
    return Path(tempfile.gettempdir()) / "sciresearch_context_sentinel_state.json"


def _effective_ceiling() -> int:
    env_val = os.environ.get("SCIRESEARCH_CONTEXT_CEILING", "").strip()
    if env_val:
        try:
            parsed = int(env_val)
            if parsed > 0:
                return parsed
        except ValueError:
            return DEFAULT_CEILING_TOKENS
    return DEFAULT_CEILING_TOKENS


def _read_latest_context(transcript_path: Path) -> tuple[int, str]:
    try:
        if not transcript_path.is_file():
            return 0, ""
        size = transcript_path.stat().st_size
        if size <= 0:
            return 0, ""
    except OSError:
        return 0, ""

    read_bytes = min(size, TAIL_INITIAL_BYTES)
    while True:
        try:
            with transcript_path.open("rb") as f:
                offset = max(0, size - read_bytes)
                f.seek(offset)
                chunk = f.read(read_bytes)
        except OSError:
            return 0, ""

        lines = chunk.splitlines()
        if offset > 0 and lines:
            lines = lines[1:]

        for raw_line in reversed(lines):
            if not raw_line.strip():
                continue
            try:
                obj = json.loads(raw_line.decode("utf-8", errors="replace"))
            except (ValueError, UnicodeDecodeError):
                continue
            if not isinstance(obj, dict):
                continue

            if obj.get("subtype") == "compact_boundary":
                cm = obj.get("compactMetadata") or {}
                if isinstance(cm, dict):
                    try:
                        post_tokens = int(cm.get("postTokens") or 0)
                    except (TypeError, ValueError):
                        post_tokens = 0
                    if post_tokens > 0:
                        return post_tokens, ""

            if obj.get("type") == "assistant" and not obj.get("isSidechain"):
                msg = obj.get("message") or {}
                if not isinstance(msg, dict):
                    continue
                usage = msg.get("usage") or {}
                if not isinstance(usage, dict):
                    continue
                try:
                    tot = (
                        int(usage.get("input_tokens") or 0)
                        + int(usage.get("cache_creation_input_tokens") or 0)
                        + int(usage.get("cache_read_input_tokens") or 0)
                    )
                except (TypeError, ValueError):
                    tot = 0
                if tot > 0:
                    return tot, str(msg.get("model") or "")

        if read_bytes >= size or read_bytes >= TAIL_MAX_BYTES:
            break
        read_bytes = min(size, TAIL_MAX_BYTES, read_bytes * 2)

    return 0, ""


def _load_state(state_file: Path) -> dict[str, Any]:
    try:
        if not state_file.is_file():
            return {"sessions": {}}
        data = json.loads(state_file.read_text(encoding="utf-8", errors="replace"))
        if isinstance(data, dict) and isinstance(data.get("sessions"), dict):
            return data
    except (OSError, ValueError):
        return {"sessions": {}}
    return {"sessions": {}}


def _save_state(state_file: Path, state_root: dict[str, Any], now: float) -> None:
    try:
        sessions = state_root.get("sessions")
        if not isinstance(sessions, dict):
            sessions = {}
            state_root["sessions"] = sessions

        expired = [
            k
            for k, v in sessions.items()
            if not isinstance(v, dict) or (now - float(v.get("updated_at") or 0.0)) > STATE_TTL_SEC
        ]
        for k in expired:
            del sessions[k]

        state_file.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(state_root, ensure_ascii=False)
        fd, tmp_name = tempfile.mkstemp(prefix="sentinel_", suffix=".tmp", dir=str(state_file.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
                f.write(payload)
            os.replace(tmp_name, state_file)
        except OSError:
            Path(tmp_name).unlink(missing_ok=True)
    except OSError:
        return


def _normalize_text(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text.lower())
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def _match_skill(prompt: str) -> str | None:
    if prompt.lstrip().startswith("/"):
        return None
    norm = _normalize_text(prompt)
    for skill_name, pattern in SKILL_RULES:
        if pattern.search(norm):
            return skill_name
    return None


def main() -> None:
    raw_stdin = sys.stdin.read()
    if not raw_stdin.strip():
        sys.exit(0)
    event = json.loads(raw_stdin)
    if not isinstance(event, dict):
        sys.exit(0)

    prompt = str(event.get("prompt") or "")
    if BYPASS_CMD_RE.match(prompt.lstrip()):
        sys.exit(0)

    now = time.time()
    transcript_raw = str(event.get("transcript_path") or "").strip()
    session_key = str(event.get("session_id") or transcript_raw or "default")
    cwd = Path(str(event.get("cwd") or os.getcwd())).resolve()
    state_file = _state_file_path()

    state_root = _load_state(state_file)
    sessions = state_root.setdefault("sessions", {})
    sess = sessions.get(session_key)
    if not isinstance(sess, dict):
        sess = {
            "warn_fired": False,
            "crit_fired": False,
            "skills_routed": [],
            "updated_at": now,
        }
        sessions[session_key] = sess

    sess.setdefault("warn_fired", False)
    sess.setdefault("crit_fired", False)
    if not isinstance(sess.get("skills_routed"), list):
        sess["skills_routed"] = []
    sess["updated_at"] = now

    messages: list[str] = []
    tokens, _ = _read_latest_context(Path(transcript_raw)) if transcript_raw else (0, "")
    ceiling = _effective_ceiling()
    pct = (tokens / ceiling) * 100.0 if tokens > 0 and ceiling > 0 else 0.0

    if tokens > 0 and pct < RESET_PCT:
        sess["warn_fired"] = False
        sess["crit_fired"] = False

    if tokens > 0 and pct >= CRIT_PCT and not sess["crit_fired"]:
        sess["crit_fired"] = True
        sess["warn_fired"] = True
        if (cwd / ".claude").is_dir() or (cwd / ".git").is_dir():
            write_live_state(cwd)
        messages.append(
            f"[Context Sentinel CRITICAL: ~{pct:.0f}% ({tokens:,}/{ceiling:,} tokens)] "
            "Approaching auto-compaction. Finish the current step concisely and output a short "
            "Next-Window Handoff block with verified disk paths and the single next action (no PII)."
        )
    elif tokens > 0 and pct >= WARN_PCT and not sess["warn_fired"]:
        sess["warn_fired"] = True
        if (cwd / ".claude").is_dir() or (cwd / ".git").is_dir():
            write_live_state(cwd)
        messages.append(
            f"[Context Sentinel: ~{pct:.0f}% ({tokens:,}/{ceiling:,} tokens)] "
            "Complete the active task and append a concise Next-Window Handoff block (no PII)."
        )

    matched_skill = _match_skill(prompt)
    if matched_skill and matched_skill not in sess["skills_routed"]:
        sess["skills_routed"].append(matched_skill)
        messages.append(
            f"[Skill Router] Detected task -> load `skills/{matched_skill}/SKILL.md` before proceeding."
        )

    _save_state(state_file, state_root, now)

    if not messages:
        sys.exit(0)

    payload = {
        "hookSpecificOutput": {
            "hookEventName": "UserPromptSubmit",
            "additionalContext": "\n\n".join(messages),
        }
    }
    sys.stdout.write(json.dumps(payload, ensure_ascii=False))
    sys.stdout.flush()
    sys.exit(0)


if __name__ == "__main__":
    try:
        main()
    except Exception:  # fail-open: hook entrypoint
        sys.exit(0)
