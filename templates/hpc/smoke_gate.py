"""Portable syntax, checkpoint, and smoke-test gate before queueing long compute runs."""

from __future__ import annotations

import argparse
import os
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

BELOW_NORMAL_PRIORITY_CLASS = 0x00004000


def _split_cli_args(raw_args: str) -> list[str]:
    if not raw_args or not raw_args.strip():
        return []
    tokens = shlex.split(raw_args, posix=False)
    return [t[1:-1] if (len(t) >= 2 and t[0] == t[-1] and t[0] in ("'", '"')) else t for t in tokens]


def _check_expected_outputs(paths: list[Path], min_lines: int) -> tuple[bool, list[str]]:
    if not paths:
        return False, []
    details: list[str] = []
    all_ok = True

    for p in paths:
        if not p.is_file():
            all_ok = False
            details.append(f"{p.name}: MISSING")
            continue
        size = p.stat().st_size
        if size == 0:
            all_ok = False
            details.append(f"{p.name}: EMPTY")
            continue
        if p.suffix.lower() == ".csv":
            try:
                with p.open("r", encoding="utf-8-sig", errors="replace") as f:
                    n_lines = sum(1 for _ in f)
                if n_lines < min_lines:
                    all_ok = False
                    details.append(f"{p.name}: INCOMPLETE ({n_lines} < {min_lines})")
                else:
                    details.append(f"{p.name}: OK ({n_lines} lines)")
            except OSError as exc:
                all_ok = False
                details.append(f"{p.name}: READ_ERROR ({exc})")
        else:
            details.append(f"{p.name}: OK ({size} B)")

    return all_ok, details


def _run_direct_lightweight(
    script_path: Path,
    extra_args: list[str],
    env_overrides: dict[str, str],
    timeout_sec: int | None = None,
) -> int:
    if script_path.suffix.lower() == ".r":
        r_bin = shutil.which("Rscript") or "Rscript"
        cmd = [r_bin, "--vanilla", str(script_path), *extra_args]
    else:
        cmd = [sys.executable, str(script_path), *extra_args]

    env = dict(os.environ)
    for k in ("HPC_SMOKE_TEST", "SMOKE_TEST", "R_REPS", "B_NULL", "N_BOOT"):
        env.pop(k, None)
    env.update(
        {
            "OMP_NUM_THREADS": "1",
            "MKL_NUM_THREADS": "1",
            "OPENBLAS_NUM_THREADS": "1",
            "VECLIB_MAXIMUM_THREADS": "1",
            "NUMEXPR_NUM_THREADS": "1",
            "LOKY_MAX_CPU_COUNT": "2",
            "POLARS_MAX_THREADS": "2",
            "PYTHONIOENCODING": "utf-8",
        }
    )
    env.update(env_overrides)

    if sys.platform == "win32":
        proc = subprocess.run(
            cmd,
            env=env,
            timeout=timeout_sec,
            check=False,
            creationflags=BELOW_NORMAL_PRIORITY_CLASS,
        )
    else:
        proc = subprocess.run(cmd, env=env, timeout=timeout_sec, check=False)
    return proc.returncode


def _run_via_wrapper(
    wrapper_path: str,
    script_path: Path,
    extra_args: list[str],
) -> int:
    cmd = [
        "powershell",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        wrapper_path,
        "-Script",
        str(script_path),
        *extra_args,
    ]
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run(cmd, env=env, check=False).returncode


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Syntax, checkpoint, and smoke gate for compute jobs.")
    parser.add_argument("--script", required=True, help="Target .py or .R script")
    parser.add_argument("--smoke-args", default="", help="Arguments passed only during smoke run")
    parser.add_argument("--full-args", default="", help="Arguments passed during full run")
    parser.add_argument("--expect-files", nargs="+", default=[], help="Expected output files")
    parser.add_argument("--min-lines", type=int, default=2, help="Minimum CSV lines for checkpoint")
    parser.add_argument("--skip-if-complete", action="store_true", help="Skip if expected files exist")
    parser.add_argument("--smoke-timeout", type=int, default=90, help="Smoke timeout in seconds")
    parser.add_argument("--smoke-only", action="store_true", help="Run only py_compile + smoke test")
    parser.add_argument("--no-queue", action="store_true", help="Run full phase directly without wrapper")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    script_path = Path(args.script).resolve()
    if not script_path.is_file():
        print(f"[SMOKE GATE ERROR] Script not found: {script_path}", file=sys.stderr)
        return 1

    if script_path.suffix.lower() == ".py":
        rc_cmp = subprocess.run([sys.executable, "-m", "py_compile", str(script_path)], check=False).returncode
        if rc_cmp != 0:
            return rc_cmp
        print(f"[PY_COMPILE OK] {script_path.name}")

    expected_paths = [Path(p).resolve() for p in args.expect_files]
    if args.skip_if_complete and expected_paths:
        ok_cp, det_cp = _check_expected_outputs(expected_paths, args.min_lines)
        if ok_cp:
            print(f"[CHECKPOINT OK] Outputs complete ({'; '.join(det_cp)}). Skipped.")
            return 0

    smoke_args = _split_cli_args(args.smoke_args)
    smoke_env = {"HPC_SMOKE_TEST": "1", "SMOKE_TEST": "1", "R_REPS": "2", "B_NULL": "5", "N_BOOT": "20"}
    t0 = time.perf_counter()
    try:
        rc_smoke = _run_direct_lightweight(script_path, smoke_args, smoke_env, timeout_sec=args.smoke_timeout)
    except subprocess.TimeoutExpired:
        print(f"[SMOKE FAIL] Timed out after {args.smoke_timeout}s.", file=sys.stderr)
        return 124
    if rc_smoke != 0:
        print(f"[SMOKE FAIL] Exited with code {rc_smoke}.", file=sys.stderr)
        return rc_smoke
    print(f"[SMOKE PASS in {time.perf_counter() - t0:.2f}s]")

    if args.smoke_only:
        return 0

    full_args = _split_cli_args(args.full_args)
    wrapper = os.environ.get("SCIRESEARCH_HPC_WRAPPER", str(Path(__file__).with_name("run_hpc_queue.ps1")))
    if args.no_queue or sys.platform != "win32":
        rc_full = _run_direct_lightweight(script_path, full_args, env_overrides={})
    else:
        rc_full = _run_via_wrapper(wrapper, script_path, full_args)

    if rc_full != 0:
        return rc_full

    if expected_paths:
        ok_out, det_out = _check_expected_outputs(expected_paths, args.min_lines)
        if not ok_out:
            print(f"[CHECK OUTPUT FAIL] Incomplete outputs: {'; '.join(det_out)}", file=sys.stderr)
            return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
