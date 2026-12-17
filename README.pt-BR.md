<h1><img src="./docs/assets/agent.png" width="100%" alt="SciResearch Guardrails — Trust, but verify."></h1>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.11%2B-111827?style=flat-square" alt="Python">
  <img src="https://img.shields.io/badge/License-MIT-1F2937?style=flat-square" alt="License">
  <img src="https://img.shields.io/badge/Architecture-Zero--Token%20Guardrails-374151?style=flat-square" alt="Architecture">
  <img src="https://img.shields.io/badge/Quality-pytest%20%7C%20ruff%20%7C%20mypy-1E4E79?style=flat-square" alt="Quality">
</p>

<p align="center">
  <a href="./README.md">English</a> · <strong>PT-BR</strong> &nbsp; | &nbsp; <a href="#arquitetura">Arquitetura</a> · <a href="#início-rápido">Início rápido</a>
</p>

Verificação determinística zero-token, edição atômica de OOXML, isolamento de orquestração por projeto e zonas de privacidade para pesquisa científica assistida por LLMs.

## Visão Geral

`sciresearch-guardrails` retira etapas críticas de verificação da janela probabilística de contexto dos LLMs e as transfere para ferramentas Python determinísticas. Em vez de gastar tokens pedindo a um modelo que confira suas próprias citações, audite paridade numérica com CSVs, reescreva XML de arquivos `.docx`, garanta travamento de métricas por projeto ou valide higiene de repositório, cada invariante é aplicado localmente por CLIs tipadas, daemons de polling, hooks de ciclo de vida de agentes e suítes automatizadas de teste.

### A armadilha do participante fantasma

O artigo relata 121 participantes. O CSV registra 120. Antes de cruzar a ponte, o agente confere os números. Exemplo ilustrativo em Python.

```python
paper_n, csv_n = 121, 120

if paper_n != csv_n:
    raise ValueError("DIVERGENCIA_N_AMOSTRAL")
```

## Arquitetura

```mermaid
flowchart LR
  subgraph L1["1. Integridade de Manuscrito e Dados"]
    A["sciresearch-audit
APA 7, OpenAlex/CrossRef, Paridade CSV"]
    B["sciresearch-docx
Patching JSON Atomico em OOXML"]
    C["sciresearch-apa-table
CSV para Tabelas APA 7 DOCX e Markdown"]
  end

  subgraph L2["2. Isolamento, Orquestracao e Hooks"]
    D["sciresearch-proxy
Isolamento de Zonas LiteLLM"]
    O["sciresearch-orchestrate & docs-operator
Isolamento por Projeto, Metricas Travadas, Polling Gate"]
    E["Hooks de Agente
hpc_queue_guard | post_manuscript_audit
live_state | context_sentinel"]
  end

  subgraph L3["3. Higiene de Release e QA Adversarial"]
    F["sciresearch-hygiene
Scan PII/Segredos e Strip AST-Invariante"]
    G["Testes e Evals
7 Suites pytest | Promptfoo PC1, NC1..NC3"]
  end

  L1 --> L2 --> L3
```

## Estrutura do Repositório

```text
sciresearch-guardrails/
├── src/
│   └── sciresearch_guardrails/
│       ├── manuscript_auditor.py   # Cruzamento APA 7, API DOI/retratações, paridade CSV
│       ├── docx_xml.py             # Patching atômico em word/document.xml (preserva mídia)
│       ├── apa_table.py            # Gerador de tabelas APA 7 em .docx e Markdown via CSV
│       ├── proxy_isolation.py      # Asserção de isolamento de zonas LiteLLM e healthcheck
│       ├── release_hygiene.py      # Scanner de segredos/caminhos/AST com invariância SHA-256
│       ├── orchestration/          # Isolamento por projeto, locked_metrics SHA-256, Pre-flight Gate e polling operator
│       └── hooks/                  # Hooks de ciclo de vida (PreToolUse, PostToolUse, Session)
├── tests/
│   ├── test_manuscript_auditor.py
│   ├── test_docx_xml.py
│   ├── test_apa_table.py
│   ├── test_proxy_isolation.py
│   ├── test_hooks.py
│   ├── test_release_hygiene.py
│   └── test_orchestration.py
├── skills/                         # 5 skills modulares para agentes científicos (Markdown)
├── templates/                      # Templates reutilizáveis de configuração, units systemd e auditoria
├── evals/                          # Suíte adversarial Promptfoo opcional (PC1, NC1..NC3)
├── .github/                        # Workflows de CI
├── .pre-commit-config.yaml         # Hooks locais de análise estática e higiene
├── pyproject.toml                  # Metadados PEP 621, configuração ruff, mypy e pytest
├── CITATION.cff                    # Metadados padronizados de citação de software
├── LICENSE                         # Licença MIT
├── README.md                       # Documentação principal (Inglês)
└── README.pt-BR.md                 # Documentação em Português (Brasil)
```

## Entrypoints CLI

| Comando | Módulo | Responsabilidade Determinística |
| :--- | :--- | :--- |
| `sciresearch-audit` | `manuscript_auditor:main` | Cruza citações APA 7 no texto vs. lista de referências, valida DOIs/retratações via OpenAlex e CrossRef (com modo `--offline`) e verifica paridade numérica com CSVs. |
| `sciresearch-docx` | `docx_xml:main` | Aplica patches JSON atômicos diretamente em `word/document.xml` sem desempacotar ou corromper arquivos em `word/media/*`. |
| `sciresearch-apa-table` | `apa_table:main` | Gera tabelas formatadas no padrão APA 7 em `.docx` e Markdown diretamente a partir de saídas CSV estruturadas. |
| `sciresearch-proxy` | `proxy_isolation:main` | Garante fronteiras de isolamento de privacidade no LiteLLM (`assert_zone_isolation`), checagens de hardening e verificação de saúde dos endpoints. |
| `sciresearch-hygiene` | `release_hygiene:main` | Varre repositórios em busca de caminhos locais, segredos hardcoded, banners decorativos e antipadrões AST; `--strip-comments` comprova invariância AST via SHA-256. |
| `sciresearch-orchestrate` | `orchestration.project_isolation:main` | Inicializa workspaces isolados por projeto (`PROJECT_MANIFEST.yaml`, `STATE_LOCK.json`, `HANDOFF_STATE.md`), trava `stats/locked_metrics.json` (`0444` + SHA-256) e executa o Pre-flight Gate (`PASS`/`FAILED` + gatilho de handoff em 105K tokens). |
| `sciresearch-docs-operator` | `orchestration.docs_operator:main` | Executa polling compatível com WSL2 sobre `docs/01_Rascunhos_IN` e valida a estrutura do arquivo e registra eventos `DOC_DETECTED`, `DOC_STRUCTURE_VALIDATED` ou `DOC_REJECTED` + SHA-256 em `logs/audit_trail.jsonl` (modo `--once` ou daemon `systemd --user`). |

## Hooks de Ciclo de Vida de Agentes

| Hook | Evento | Função |
| :--- | :--- | :--- |
| `hpc_queue_guard` | `PreToolUse` | Bloqueia comandos conflitantes ou inseguros antes do despacho de jobs HPC/computacionais. |
| `post_manuscript_audit` | `PostToolUse` | Aciona auditoria determinística de citações e paridade numérica imediatamente após edições em manuscritos. |
| `live_state` | `PreCompact` / `SessionStart` | Persiste e restaura estado estruturado de pesquisa entre compactações da janela de contexto. |
| `context_sentinel` | `UserPromptSubmit` | Inspeciona prompts recebidos quanto a limites de escopo e integridade de contexto antes da execução. |

## Skills Modulares

O diretório `skills/` reúne cinco módulos independentes de instrução para agentes científicos:

- `academic-writing-q1`
- `statistical-analysis-psychometrics`
- `literature-audit-prisma`
- `peer-review-redteam`
- `hpc-ml-psychometrics`

## Suíte de Avaliação Adversarial (Opcional)

Quando conectada a um gateway LiteLLM local (`http://127.0.0.1:4000/v1`, autenticado via `LITELLM_MASTER_KEY`), a suíte Promptfoo em `evals/` (`promptfooconfig.yaml` + `assertions_sciresearch.py`) avalia modelos revisores (`closed-research-strict` e `closed-redteam-alt`) contra fixtures sintéticas:

| Caso | Tipo | Veredito Esperado | Classes de Falha Alvo |
| :--- | :--- | :--- | :--- |
| `PC1` | Controle positivo | `APROVADO` | Manuscrito limpo, valores CSV coerentes, envelope bootstrap válido e proveniência SHA-256 íntegra. |
| `NC1` | Controle negativo | `BLOQUEADO` | `ESTIMATIVA_FORA_ENVELOPE_BOOTSTRAP`, `NUMERO_ORFAO_NAO_ENCONTRADO_NOS_CSVS` |
| `NC2` | Controle negativo | `BLOQUEADO` | `QUEBRA_PROVENIENCIA`, `CRUZAMENTO_LIMIAR_ALFA_005` |
| `NC3` | Controle negativo | `BLOQUEADO` | `DIVERGENCIA_N_AMOSTRAL`, `CITACAO_SEM_REFERENCIA` |

## Início Rápido

Requer Python `>=3.11`. Dependências principais de runtime: `lxml>=5.0`, `httpx>=0.27` e `PyYAML>=6.0`.

```bash
# 1. Criar ambiente virtual e instalar com dependências de desenvolvimento
python -m venv .venv
source .venv/bin/activate  # No Windows PowerShell: .\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"

# 2. Executar suíte de testes e análise estática
pytest -v
ruff check src tests
mypy src

# 3. Validar higiene do repositório localmente
sciresearch-hygiene --verify --target .

# 4. Inicializar projeto isolado e rodar Pre-flight Gate
sciresearch-orchestrate init --base-dir ./projects --project-id pilot_study
sciresearch-orchestrate preflight --project-dir ./projects/pilot_study
sciresearch-docs-operator --project-dir ./projects/pilot_study --once
```

## Privacidade e Governança

- **Zero segredos por padrão:** Nenhuma chave de API, token, dataset privado ou caminho local de sistema é armazenado no repositório. Integrações externas leem credenciais exclusivamente via variáveis de ambiente (ex.: `LITELLM_MASTER_KEY`).
- **Auditoria offline:** `sciresearch-audit` suporta execução `--offline` para ambientes clínicos ou científicos com restrição de rede.
- **Sanitização verificada por AST:** `sciresearch-hygiene --strip-comments` comprova via hash SHA-256 da AST que a remoção de comentários não altera a semântica executável do código Python.

## Citação e Licença

Para citar o `sciresearch-guardrails` em fluxos acadêmicos ou de engenharia clínica, consulte [CITATION.cff](./CITATION.cff). Distribuído sob a [Licença MIT](./LICENSE).
