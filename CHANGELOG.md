# Changelog

All notable changes to `sciresearch-guardrails` are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.3.0] - 2026-12-17

### Added
- **Semantic metric-to-column/row binding in `manuscript_auditor.py`**: introduced `CsvNumberEntry`, canonical metric alias normalization, dual wide/long CSV binding, and blocking status `METRIC_BINDING_MISMATCH` (exit code `2`) to prevent false-positive `EXACT_PARITY` when values are swapped across columns or rows (e.g., `CFI` vs. `RMSEA`).
- **Deterministic structural validation in `orchestration.docs_operator`**: added `validate_document_structure` covering zero-byte rejection and format-specific integrity checks for `.docx` (ZIP + XXE-safe `word/document.xml` parsing), `.pdf` (`%PDF-`/`%%EOF`), `.csv`, `.json`, `.md`, `.txt`, and `.tex`.
- **Granular audit trail lifecycle events**: split `DOC_VALIDATED` into `DOC_DETECTED`, `DOC_STRUCTURE_VALIDATED`, and `DOC_REJECTED` (with `reason` metadata and idempotency across both terminal states).
- **Synthetic tampering regression tests**: expanded `tests/test_manuscript_auditor.py` and `tests/test_orchestration.py` with swapped-metric CSV attacks, zero-byte/corrupt `.docx`, broken `.json`, and invalid `.pdf` scenarios.
- `CHANGELOG.md` tracking release history from `v0.1.0` onward.

### Changed
- Updated `hooks/post_manuscript_audit.py` to surface `METRIC_BINDING_MISMATCH` alerts alongside `ORPHAN_NUMBER` and citation mismatches.
- Migrated `tests/test_orchestration.py` from `pytest`-only fixtures to stdlib `unittest` for full runner parity across all 7 test suites.
- Updated package metadata and `CITATION.cff` to `0.3.0`.

## [0.2.0] - 2026-12-17

### Added
- Project-isolated orchestration module (`sciresearch_guardrails.orchestration.project_isolation`) with `PROJECT_MANIFEST.yaml`, `STATE_LOCK.json`, `HANDOFF_STATE.md`, `stats/locked_metrics.json` (`chmod 444` + SHA-256), pre-flight gate, and JSONL audit trail.
- WSL2-compatible polling document operator (`sciresearch_guardrails.orchestration.docs_operator`) and `systemd --user` service template.
- Automated orchestration test suite (`tests/test_orchestration.py`).

## [0.1.0] - 2026-12-08

### Added
- Initial public release with deterministic APA 7 citation/DOI/numeric parity auditor (`sciresearch-audit`), atomic OOXML `.docx` surgery (`sciresearch-docx`), APA 7 table generator (`sciresearch-apa-table`), LiteLLM Closed/Open privacy zone validator (`sciresearch-proxy`), and repository release hygiene scanner (`sciresearch-hygiene`).
- Portable Claude Code lifecycle hooks and reusable scientific skill packs.
