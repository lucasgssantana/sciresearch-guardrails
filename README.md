<h1><img src="./docs/assets/agent.png" width="100%" alt="SciResearch Guardrails — Trust, but verify."></h1>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.11%2B-111827?style=flat-square" alt="Python">
  <img src="https://img.shields.io/badge/License-MIT-1F2937?style=flat-square" alt="License">
  <img src="https://img.shields.io/badge/Architecture-Zero--Token%20Guardrails-374151?style=flat-square" alt="Architecture">
  <img src="https://img.shields.io/badge/Quality-pytest%20%7C%20ruff%20%7C%20mypy-1E4E79?style=flat-square" alt="Quality">
</p>

<p align="center">
  <strong>English</strong> · <a href="./README.pt-BR.md">PT-BR</a> &nbsp; | &nbsp; <a href="#architecture">Architecture</a> · <a href="#quickstart">Quickstart</a>
</p>

Deterministic zero-token verification, atomic OOXML surgery, project orchestration isolation, and privacy zone guardrails for LLM-assisted scientific research.

## Overview

`sciresearch-guardrails` moves high-risk verification steps out of probabilistic LLM context windows and into deterministic Python tooling. Instead of spending tokens asking a model to inspect its own citations, check CSV numeric parity, rewrite `.docx` XML safely, enforce per-project metric locks, or audit repository hygiene, each invariant is enforced locally by typed CLIs, polling daemons, agent lifecycle hooks, and automated test suites.

### The phantom participant

The paper reports 121 participants. The CSV accounts for 120. Before crossing the bridge, the agent checks the numbers. A small Python example illustrates the mismatch.

```python
paper_n, csv_n = 121, 120

if paper_n != csv_n:
    raise ValueError("DIVERGENCIA_N_AMOSTRAL")
```

## Architecture

```mermaid
flowchart LR
  subgraph L1["1. Manuscript and Data Integrity"]
    A["sciresearch-audit
APA 7, OpenAlex/CrossRef, CSV Parity"]
    B["sciresearch-docx
Atomic OOXML JSON Patching"]
    C["sciresearch-apa-table
CSV to APA 7 DOCX and Markdown"]
  end

  subgraph L2["2. Runtime Isolation, Orchestration and Hooks"]
    D["sciresearch-proxy
LiteLLM Zone Isolation"]
    O["sciresearch-orchestrate & docs-operator
Project Isolation, Locked Metrics, Polling Gate"]
    E["Agent Hooks
hpc_queue_guard | post_manuscript_audit
live_state | context_sentinel"]
  end

  subgraph L3["3. Release Hygiene and Adversarial QA"]
    F["sciresearch-hygiene
PII/Secret Scan and AST-Invariant Strip"]
    G["Test and Eval Suites
7 pytest Suites | Promptfoo PC1, NC1..NC3"]
  end

  L1 --> L2 --> L3
```

## Repository Structure

```text
sciresearch-guardrails/
├── src/
│   └── sciresearch_guardrails/
│       ├── manuscript_auditor.py   # APA 7 cross-check, DOI/retraction API, CSV parity
│       ├── docx_xml.py             # Atomic word/document.xml patching (preserves media)
│       ├── apa_table.py            # CSV to APA 7 .docx and Markdown table builder
│       ├── proxy_isolation.py      # LiteLLM privacy zone assertion and healthcheck
│       ├── release_hygiene.py      # Secret/path/AST scanner with SHA-256 AST invariance
│       ├── orchestration/          # Project isolation, locked_metrics SHA-256, Pre-flight Gate, polling operator
│       └── hooks/                  # Agent lifecycle hooks (PreToolUse, PostToolUse, Session)
├── tests/
│   ├── test_manuscript_auditor.py
│   ├── test_docx_xml.py
│   ├── test_apa_table.py
│   ├── test_proxy_isolation.py
│   ├── test_hooks.py
│   ├── test_release_hygiene.py
│   └── test_orchestration.py
├── skills/                         # 5 modular scientific agent skills (Markdown)
├── templates/                      # Reusable configuration, systemd units, and audit templates
├── evals/                          # Optional Promptfoo adversarial suite (PC1, NC1..NC3)
├── .github/                        # CI workflows
├── .pre-commit-config.yaml         # Local static analysis and hygiene hooks
├── pyproject.toml                  # PEP 621 package metadata, ruff, mypy, pytest config
├── CITATION.cff                    # Machine-readable software citation metadata
├── LICENSE                         # MIT License
├── README.md                       # Primary documentation (English)
└── README.pt-BR.md                 # Documentation in Portuguese (Brazil)
```

## CLI Entrypoints

| Command | Module | Deterministic Responsibility |
| :--- | :--- | :--- |
| `sciresearch-audit` | `manuscript_auditor:main` | Cross-checks APA 7 in-text citations vs. reference list, verifies DOIs/retractions via OpenAlex and CrossRef (with `--offline` mode), and validates CSV numeric parity. |
| `sciresearch-docx` | `docx_xml:main` | Applies atomic JSON patches directly to `word/document.xml` without unpacking or corrupting `word/media/*` assets. |
| `sciresearch-apa-table` | `apa_table:main` | Generates publication-formatted APA 7 tables in `.docx` and Markdown directly from structured CSV outputs. |
| `sciresearch-proxy` | `proxy_isolation:main` | Enforces LiteLLM privacy zone boundaries (`assert_zone_isolation`), hardening checks, and endpoint health verification. |
| `sciresearch-hygiene` | `release_hygiene:main` | Scans repositories for local paths, hardcoded secrets, decorative banners, and AST anti-patterns; `--strip-comments` verifies SHA-256 AST invariance. |
| `sciresearch-orchestrate` | `orchestration.project_isolation:main` | Initializes isolated project workspaces (`PROJECT_MANIFEST.yaml`, `STATE_LOCK.json`, `HANDOFF_STATE.md`), locks `stats/locked_metrics.json` (`0444` + SHA-256), and runs the Pre-flight Gate (`PASS`/`FAILED` + 105K token handoff trigger). |
| `sciresearch-docs-operator` | `orchestration.docs_operator:main` | Runs a WSL2-safe polling document gate over `docs/01_Rascunhos_IN` and validates file structure and records `DOC_DETECTED`, `DOC_STRUCTURE_VALIDATED`, or `DOC_REJECTED` + SHA-256 entries in `logs/audit_trail.jsonl` (supports `--once` or persistent `systemd --user` daemon mode). |

## Agent Lifecycle Hooks

| Hook | Lifecycle Event | Function |
| :--- | :--- | :--- |
| `hpc_queue_guard` | `PreToolUse` | Prevents conflicting or unsafe execution commands before HPC/compute job dispatch. |
| `post_manuscript_audit` | `PostToolUse` | Triggers deterministic citation and numeric parity checks immediately after manuscript edits. |
| `live_state` | `PreCompact` / `SessionStart` | Persists and restores structured research state across context window compactions. |
| `context_sentinel` | `UserPromptSubmit` | Screens incoming prompts for boundary and context integrity before agent execution. |

## Modular Skills

The `skills/` directory provides five standalone instruction modules designed for research agents:

- `academic-writing-q1`
- `statistical-analysis-psychometrics`
- `literature-audit-prisma`
- `peer-review-redteam`
- `hpc-ml-psychometrics`

## Adversarial Evaluation Suite (Optional)

When paired with a local LiteLLM gateway (`http://127.0.0.1:4000/v1`, authenticated via `LITELLM_MASTER_KEY`), the `evals/` Promptfoo suite (`promptfooconfig.yaml` + `assertions_sciresearch.py`) evaluates reviewer models (`closed-research-strict` and `closed-redteam-alt`) against synthetic fixtures:

| Case | Type | Expected Verdict | Target Failure Classes |
| :--- | :--- | :--- | :--- |
| `PC1` | Positive control | `APPROVED` | Clean manuscript, matching CSV values, valid bootstrap envelope and SHA-256 provenance. |
| `NC1` | Negative control | `BLOCKED` | `ESTIMATIVA_FORA_ENVELOPE_BOOTSTRAP`, `NUMERO_ORFAO_NAO_ENCONTRADO_NOS_CSVS` |
| `NC2` | Negative control | `BLOCKED` | `QUEBRA_PROVENIENCIA`, `CRUZAMENTO_LIMIAR_ALFA_005` |
| `NC3` | Negative control | `BLOCKED` | `DIVERGENCIA_N_AMOSTRAL`, `CITACAO_SEM_REFERENCIA` |

## Quickstart

Requires Python `>=3.11`. Core runtime dependencies are `lxml>=5.0`, `httpx>=0.27`, and `PyYAML>=6.0`.

```bash
# 1. Create a virtual environment and install with dev tools
python -m venv .venv
source .venv/bin/activate  # On Windows PowerShell: .\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"

# 2. Run the test suite and static checks
pytest -v
ruff check src tests
mypy src

# 3. Verify repository hygiene locally
sciresearch-hygiene --verify --target .

# 4. Initialize an isolated project and run Pre-flight Gate
sciresearch-orchestrate init --base-dir ./projects --project-id pilot_study
sciresearch-orchestrate preflight --project-dir ./projects/pilot_study
sciresearch-docs-operator --project-dir ./projects/pilot_study --once
```

## Privacy and Governance Boundary

- **Zero-secret default:** No API keys, bearer tokens, private datasets, or local filesystem paths are stored in the repository. External proxy integrations read credentials exclusively from environment variables (e.g., `LITELLM_MASTER_KEY`).
- **Offline-capable auditing:** `sciresearch-audit` supports `--offline` execution for air-gapped or restricted clinical/research environments.
- **AST-verified sanitization:** `sciresearch-hygiene --strip-comments` validates via SHA-256 AST hashing that comment removal does not alter executable Python semantics.

## Citation and License

If you use `sciresearch-guardrails` in academic or clinical engineering workflows, see [CITATION.cff](./CITATION.cff) for structured citation metadata. Released under the [MIT License](./LICENSE).
