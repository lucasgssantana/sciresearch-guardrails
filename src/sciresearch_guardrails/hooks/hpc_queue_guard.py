"""Portable PreToolUse hook guarding against CPU oversubscription and raw heavy DOCX reads."""

from __future__ import annotations

import json
import os
import re
import shlex
import sys
from pathlib import Path

STATS_ML_PACKAGES_RE = re.compile(
    r"\b("
    r"sklearn|scikit-learn|scikit_learn|sklearnex|lightgbm|xgboost|catboost|optuna|shap|numba|"
    r"statsmodels|pingouin|semopy|factor_analyzer|factor-analyzer|lifelines|imblearn|imbalanced-learn|"
    r"pyirt|girth|torch|onnxruntime"
    r")\b",
    re.IGNORECASE,
)

SCIPY_STATS_RE = re.compile(
    r"(\bscipy\.stats\b|\bfrom\s+scipy\s+import\s+[^\n]*\bstats\b|\bscipy\.optimize\b)",
    re.IGNORECASE,
)

PY_FILE_IMPORT_RE = re.compile(
    r"^\s*(?:import|from)\s+("
    r"sklearn|sklearnex|lightgbm|xgboost|catboost|optuna|shap|numba|"
    r"statsmodels|pingouin|semopy|factor_analyzer|lifelines|imblearn|pyirt|girth|torch"
    r")\b",
    re.MULTILINE,
)

RSCRIPT_BIN_RE = re.compile(
    r"(?:^|[;&|]\s*|\s)(?:[\"'A-Za-z0-9_:/\\.-]*?)?(?:Rscript(?:\.exe)?|R(?:\.exe)?\s+CMD\s+BATCH)\b",
    re.IGNORECASE,
)

PYTHON_BIN_RE = re.compile(
    r"(?:^|[;&|]\s*|\s)(?:[\"'A-Za-z0-9_:/\\.-]*?python(?:3(?:\.\d+)?)?(?:\.exe)?[\"'']?)\b",
    re.IGNORECASE,
)

SAFE_BYPASS_RE = re.compile(
    r"(\brun_hpc_queue\.ps1\b|-m\s+py_compile\b|\bsciresearch-docx\b|\bsciresearch-audit\b|"
    r"\bdocx_xml\b|\bmanuscript_auditor\b)",
    re.IGNORECASE,
)

DOCX_READER_RE = re.compile(
    r"\b(python(?:3(?:\.\d+)?)?(?:\.exe)?|uv(?:\.exe)?\s+run|Get-Content|gc|cat|head|tail|pandoc)\b",
    re.IGNORECASE,
)

DOCX_IMPORT_RE = re.compile(r"^\s*(?:import|from)\s+docx\b", re.MULTILINE)
DOCX_LITERAL_RE = re.compile(
    r'([A-Za-z]:[\\/][^\r\n"\'()<>|]+?\.docx|[^\r\n"\'\s()<>|]+?\.docx)', re.IGNORECASE
)


def _normalize_path(raw_path: str, cwd: str) -> Path:
    cleaned = raw_path.strip().strip("\"'")
    msys_match = re.match(r"^/([a-zA-Z])/(.*)$", cleaned)
    if msys_match:
        cleaned = f"{msys_match.group(1).upper()}:/{msys_match.group(2)}"
    p = Path(cleaned)
    if not p.is_absolute():
        p = Path(cwd) / p
    return p


def _extract_script_candidate(cmd: str, ext: str) -> str | None:
    try:
        tokens = shlex.split(cmd, posix=False)
    except ValueError:
        tokens = cmd.split()

    ext_lower = ext.lower()
    for tok in tokens:
        clean = tok.strip("\"'")
        if clean.lower().endswith(ext_lower) and not clean.startswith("-"):
            return clean
    return None


def _extract_all_candidates(text: str, ext: str) -> list[str]:
    candidates: list[str] = []
    seen: set[str] = set()
    ext_lower = ext.lower()

    try:
        tokens = shlex.split(text, posix=False)
    except ValueError:
        tokens = text.split()

    for tok in tokens:
        clean = tok.strip("\"'")
        if clean.lower().endswith(ext_lower) and not clean.startswith("-") and clean not in seen:
            seen.add(clean)
            candidates.append(clean)

    if ext_lower == ".docx":
        for match in DOCX_LITERAL_RE.finditer(text):
            lit = match.group(1).strip("\"'")
            if len(lit) > 2 and lit[0] in ("r", "R") and lit[1] in ("'", '"'):
                lit = lit[2:]
            if lit and not lit.startswith("-") and lit not in seen:
                seen.add(lit)
                candidates.append(lit)

    return candidates


def _find_heavy_docx_target(cmd: str, cwd: str, threshold_bytes: int) -> tuple[Path, int] | None:
    for cand in _extract_all_candidates(cmd, ".docx"):
        p = _normalize_path(cand, cwd)
        try:
            if p.is_file():
                sz = p.stat().st_size
                if sz >= threshold_bytes:
                    return p, sz
        except OSError:
            continue

    py_cand = _extract_script_candidate(cmd, ".py")
    if py_cand:
        py_path = _normalize_path(py_cand, cwd)
        try:
            if py_path.is_file():
                head_text = py_path.read_text(encoding="utf-8", errors="ignore")[:65536]
                if DOCX_IMPORT_RE.search(head_text):
                    for lit in _extract_all_candidates(head_text, ".docx"):
                        for base_dir in (py_path.parent, Path(cwd)):
                            p = _normalize_path(lit, str(base_dir))
                            if p.is_file():
                                sz = p.stat().st_size
                                if sz >= threshold_bytes:
                                    return p, sz
        except OSError:
            return None
    return None


def _file_is_stats_or_ml(py_path: Path) -> bool:
    try:
        if not py_path.is_file():
            return False
        with py_path.open("r", encoding="utf-8", errors="ignore") as f:
            head_text = f.read(65536)
    except OSError:
        return False

    return bool(PY_FILE_IMPORT_RE.search(head_text) or SCIPY_STATS_RE.search(head_text))


def _deny(reason: str) -> None:
    payload = {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }
    sys.stdout.write(json.dumps(payload, ensure_ascii=False))
    sys.stdout.flush()
    sys.exit(0)


def main() -> None:
    raw_stdin = sys.stdin.read()
    if not raw_stdin.strip():
        sys.exit(0)
    event = json.loads(raw_stdin)
    if not isinstance(event, dict):
        sys.exit(0)

    tool_name = str(event.get("tool_name", ""))
    if tool_name not in {"Bash", "PowerShell", "bash", "powershell"}:
        sys.exit(0)

    tool_input = event.get("tool_input") or {}
    cmd = str(tool_input.get("command", "")).strip()
    if not cmd or SAFE_BYPASS_RE.search(cmd):
        sys.exit(0)

    cwd = str(event.get("cwd") or os.getcwd())
    wrapper = os.environ.get("SCIRESEARCH_HPC_WRAPPER", "run_hpc_queue.ps1")
    r_optimizer = os.environ.get("SCIRESEARCH_R_OPTIMIZER", "r_psychometrics_optimizer.R")
    docx_threshold = int(os.environ.get("SCIRESEARCH_DOCX_MAX_BYTES", "1048576"))

    if RSCRIPT_BIN_RE.search(cmd):
        if re.search(r"\s(--version|-V)\b", cmd) and ".r" not in cmd.lower():
            sys.exit(0)
        r_candidate = _extract_script_candidate(cmd, ".r")
        if r_candidate:
            resolved_r = _normalize_path(r_candidate, cwd).as_posix()
            _deny(
                f"[HPC Queue Guard] Direct R execution blocked to prevent oversubscription. "
                f'Ensure `{r_optimizer}` is sourced and run via `{wrapper}`: -Script "{resolved_r}".'
            )
        if re.search(r"\b(lavaan|mirt|psych|bootnet|EGAnet|brms|lme4|cfa|sem)\b", cmd, re.IGNORECASE):
            _deny(
                f"[HPC Queue Guard] Inline R psychometric run blocked. Save as .R and route via `{wrapper}`."
            )

    if re.search(r"\buv(?:\.exe)?\s+run\b", cmd, re.IGNORECASE) and (
        STATS_ML_PACKAGES_RE.search(cmd) or "--with scipy" in cmd.lower()
    ):
        py_cand = _extract_script_candidate(cmd, ".py")
        target = _normalize_path(py_cand, cwd).as_posix() if py_cand else "<SCRIPT.py>"
        _deny(
            f"[HPC Queue Guard] Ephemeral `uv run --with` blocked for statistical/ML loads. "
            f"Route `{target}` through `{wrapper}`."
        )

    if PYTHON_BIN_RE.search(cmd):
        if re.search(r"\s(--version|-V|-m\s+pip\b|-m\s+venv\b)\b", cmd):
            sys.exit(0)
        if re.search(r"\s-c\s+", cmd):
            if STATS_ML_PACKAGES_RE.search(cmd) or SCIPY_STATS_RE.search(cmd):
                _deny(
                    f"[HPC Queue Guard] Inline `python -c` statistical/ML run blocked. "
                    f"Save to a .py script, run `py_compile`, and route via `{wrapper}`."
                )
        else:
            py_candidate = _extract_script_candidate(cmd, ".py")
            if py_candidate:
                resolved_py = _normalize_path(py_candidate, cwd)
                if _file_is_stats_or_ml(resolved_py):
                    _deny(
                        f"[HPC Queue Guard] Direct statistical/ML script execution blocked. "
                        f"Route `{resolved_py.as_posix()}` via `{wrapper}`."
                    )

    if DOCX_READER_RE.search(cmd):
        heavy_docx = _find_heavy_docx_target(cmd, cwd, docx_threshold)
        if heavy_docx is not None:
            docx_path, size_bytes = heavy_docx
            size_mb = size_bytes / 1_048_576.0
            docx_posix = docx_path.as_posix()
            _deny(
                f'[DOCX Heavy Guard] Raw read/edit blocked on large DOCX ({size_mb:.2f} MB): "{docx_posix}". '
                f"Use `sciresearch-docx summary|extract|apply` instead."
            )

    sys.exit(0)


if __name__ == "__main__":
    try:
        main()
    except Exception:  # fail-open: hook entrypoint
        sys.exit(0)
