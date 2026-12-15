---
name: hpc-ml-psychometrics
description: CPU-bounded execution protocol for heavy psychometrics and machine learning audits using global queue locking, low-priority scheduling, and OOXML manuscript tooling.
---

# High-Performance Local Execution Protocol

## Execution Guardrails
1. **Global Queue Serialization:** Route heavy `.py` or `.R` jobs through `templates/hpc/run_hpc_queue.ps1` (Named Mutex + `BelowNormal` priority) so concurrent agents do not oversubscribe CPU cores or starve local proxy services.
2. **Thread Control in Python:** Set `OMP_NUM_THREADS="1"`, `MKL_NUM_THREADS="1"`, and `OPENBLAS_NUM_THREADS="1"` before importing `numpy`, `scipy`, or `sklearn`. Keep `outer_workers * inner_threads <= max(1, cores - 2)`.
3. **Compact Context Discipline:** Write full result tables to `.csv` and plots at `300 DPI` on disk. Report only runtime telemetry, verified point estimates with 95% CIs, and artifact paths.
4. **Large DOCX Manuscripts (>= 1 MB):** Never load large `.docx` archives via raw document readers. Use `sciresearch-docx summary|extract|apply` and `sciresearch-audit` to preserve binary media and verify citations/numbers deterministically.
