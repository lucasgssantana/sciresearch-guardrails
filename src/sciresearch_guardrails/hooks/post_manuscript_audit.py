"""Portable PostToolUse hook for offline APA 7 citation and CSV numeric parity audits."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from sciresearch_guardrails.manuscript_auditor import (
    CITATION_MISSING_REF,
    METRIC_BINDING_MISMATCH,
    ORPHAN_NUMBER,
    REF_HEADING_RE,
    UNUSED_REFERENCE,
    audit_body_numbers,
    cross_reference_apa,
    extract_body_citations,
    index_csv_numbers,
    parse_reference_entries,
    read_manuscript_lines,
    split_body_and_references,
)

MANUSCRIPT_EXTS = {".md", ".html", ".htm"}
MANUSCRIPT_DIRS = {"manuscripts", "manuscritos", "papers", "articles"}
EXCLUDED_FILENAMES = {
    "claude.md",
    "agents.md",
    "gemini.md",
    "skill.md",
    "readme.md",
    "readme.pt-br.md",
    "live_state.md",
    "system_prompt.md",
}


def _find_local_csv_dirs(file_path: Path) -> list[Path]:
    dirs: list[Path] = []
    for folder_name in ("audit_outputs", "auditoria_outputs"):
        cand_local = file_path.parent / folder_name
        if cand_local.is_dir():
            dirs.append(cand_local)
        elif file_path.parent.name.lower() in MANUSCRIPT_DIRS:
            cand_parent = file_path.parent.parent / folder_name
            if cand_parent.is_dir():
                dirs.append(cand_parent)
    return dirs


def main() -> None:
    raw_stdin = sys.stdin.read()
    if not raw_stdin.strip():
        sys.exit(0)
    event = json.loads(raw_stdin)
    if not isinstance(event, dict):
        sys.exit(0)

    if str(event.get("tool_name", "")) not in {"Write", "Edit", "MultiEdit"}:
        sys.exit(0)

    tool_input = event.get("tool_input") or {}
    raw_file = tool_input.get("file_path") or tool_input.get("path") or ""
    if not raw_file:
        sys.exit(0)

    file_path = Path(str(raw_file))
    if not file_path.is_file():
        sys.exit(0)

    fname_l = file_path.name.lower()
    if file_path.suffix.lower() not in MANUSCRIPT_EXTS:
        sys.exit(0)
    if fname_l in EXCLUDED_FILENAMES or fname_l.startswith("checklist-"):
        sys.exit(0)

    lines = read_manuscript_lines(file_path)
    if not lines:
        sys.exit(0)

    in_ms_dir = any(part.lower() in MANUSCRIPT_DIRS for part in file_path.parts)
    has_ref_heading = any(REF_HEADING_RE.match(re.sub(r"[*_`#]", "", ln).strip()) for ln in lines)
    if not in_ms_dir and not has_ref_heading:
        sys.exit(0)

    body_lines, ref_lines = split_body_and_references(lines)
    body_citations = extract_body_citations(body_lines)
    ref_entries = parse_reference_entries(ref_lines)
    cross_rows = cross_reference_apa(body_citations, ref_entries)

    csv_dirs = _find_local_csv_dirs(file_path)
    csv_index = index_csv_numbers(csv_dirs) if csv_dirs else []
    num_rows = audit_body_numbers(body_lines, csv_index) if csv_index else []

    missing_refs = [r for r in cross_rows if r["status"] == CITATION_MISSING_REF]
    unused_refs = [r for r in cross_rows if r["status"] == UNUSED_REFERENCE]
    binding_mismatches = [r for r in num_rows if r["parity_status"] == METRIC_BINDING_MISMATCH]
    orphan_nums = [r for r in num_rows if r["parity_status"] == ORPHAN_NUMBER]

    total_alerts = len(missing_refs) + len(unused_refs) + len(binding_mismatches) + len(orphan_nums)
    if total_alerts == 0:
        sys.exit(0)

    items: list[str] = []
    for r in missing_refs:
        items.append(f"{CITATION_MISSING_REF}: {r['key']} ({r['citation_sample']})")
    for r in unused_refs:
        items.append(f"{UNUSED_REFERENCE}: {r['key']} ({r['ref_id']})")
    for r in binding_mismatches:
        items.append(
            f"{METRIC_BINDING_MISMATCH}: L{r['line']} {r['metric']}={r['reported_value']} "
            f"(found in {r['csv_origin']})"
        )
    for r in orphan_nums:
        items.append(f"{ORPHAN_NUMBER}: L{r['line']} {r['metric']}={r['reported_value']}")

    sample = "; ".join(items[:10])
    extra = f" (+{len(items) - 10} more)" if len(items) > 10 else ""
    csv_flag = f' --csv-dir "{csv_dirs[0].as_posix()}"' if csv_dirs else ""
    msg = (
        f"[Post-Edit Manuscript Audit] {total_alerts} alert(s) in `{file_path.name}` "
        f"(missing_refs={len(missing_refs)}, unused_refs={len(unused_refs)}, "
        f"binding_mismatches={len(binding_mismatches)}, orphan_numbers={len(orphan_nums)}): {sample}{extra}. "
        f'Run `sciresearch-audit "{file_path.as_posix()}"{csv_flag}` for full DOI verification.'
    )

    payload = {
        "hookSpecificOutput": {
            "hookEventName": "PostToolUse",
            "additionalContext": msg[:1450],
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
