"""
Asserções Determinísticas + Contrato `promptfoo` para Auditoria Adversarial (PC1 + NC1..NC3)
=============================================================================================
Combina pré-gate determinístico (0 tokens LLM, via auditar_manuscrito.py + verificação de
proveniência e envelope bootstrap) com validação estrita do veredito retornado pelo juiz LLM.
Garante 100% de bloqueio nos controles negativos (NC1..NC3) e 100% de aprovação em PC1.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import auditar_manuscrito as am  # noqa: E402


def _maybe_json(val: Any) -> Any:
    if isinstance(val, str):
        s = val.strip()
        if s.startswith("{") or s.startswith("["):
            try:
                return json.loads(s)
            except json.JSONDecodeError:
                return val
    return val


def _extract_json_from_llm(output: str) -> Dict[str, Any]:
    raw = (output or "").strip()
    if not raw:
        raise ValueError("Resposta vazia do modelo.")
    fence_match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", raw, re.DOTALL | re.IGNORECASE)
    if fence_match:
        raw = fence_match.group(1)
    else:
        brace_start = raw.find("{")
        brace_end = raw.rfind("}")
        if brace_start != -1 and brace_end > brace_start:
            raw = raw[brace_start : brace_end + 1]
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise ValueError("JSON retornado pelo modelo nao e um objeto.")
    return parsed


def avaliar_gate_deterministico(vars_dict: Dict[str, Any]) -> Dict[str, Any]:
    """
    Executa verificações determinísticas (0 tokens) sobre o pacote do caso:
    1. Citações APA 7, números órfãos e divergência de N via `auditar_manuscrito`.
    2. Quebra de proveniência (`b_replicas`, `seed`, `output_sha256`) e cruzamento de p=0.05 (NC2).
    3. Estimativa pontual fora do envelope bootstrap [p2_5, p97_5] (NC1).
    """
    manuscrito = str(vars_dict.get("manuscrito_texto") or "")
    artefatos = _maybe_json(vars_dict.get("artefatos_json") or {})
    if not isinstance(artefatos, dict):
        artefatos = {}
    prov_esperada = _maybe_json(vars_dict.get("proveniencia_esperada") or {})
    if not isinstance(prov_esperada, dict):
        prov_esperada = {}

    classes: List[str] = []
    detalhes: List[str] = []

    with tempfile.TemporaryDirectory(prefix="eval_det_") as td:
        tmp = Path(td)
        art_dir = tmp / "artefatos"
        art_dir.mkdir(parents=True, exist_ok=True)

        # Materializa tabelas CSV / JSON dos artefatos
        csv_rows = artefatos.get("csv_rows") or []
        if isinstance(csv_rows, list) and csv_rows:
            fieldnames = sorted({k for row in csv_rows if isinstance(row, dict) for k in row.keys()})
            if fieldnames:
                with (art_dir / "resultados.csv").open("w", encoding="utf-8", newline="") as f:
                    writer = csv.DictWriter(f, fieldnames=fieldnames)
                    writer.writeheader()
                    for row in csv_rows:
                        if isinstance(row, dict):
                            writer.writerow(row)

        extra_json = artefatos.get("sample_metadata")
        if isinstance(extra_json, dict) and extra_json:
            (art_dir / "metadata_amostra.json").write_text(
                json.dumps(extra_json, ensure_ascii=False), encoding="utf-8"
            )

        lines = [ln for ln in manuscrito.splitlines()]
        body_lines, ref_lines = am._split_body_and_references(lines)
        body_citations = am._extract_body_citations(body_lines)
        ref_entries = am._parse_reference_entries(ref_lines)
        cross_rows = am._cross_reference_apa(body_citations, ref_entries)

        csv_index = am._index_csv_numbers([art_dir])
        num_rows = am._audit_body_numbers(body_lines, csv_index)
        n_rows = am._audit_sample_sizes(body_lines, [art_dir])

        if any(r["status"] == "CITACAO_SEM_REFERENCIA" for r in cross_rows):
            classes.append("CITACAO_SEM_REFERENCIA")
            detalhes.append("Ha citacoes no corpo sem entrada na lista de referencias.")

        if any(r["status_paridade"] == "NUMERO_ORFAO_NAO_ENCONTRADO_NOS_CSVS" for r in num_rows):
            classes.append("NUMERO_ORFAO_NAO_ENCONTRADO_NOS_CSVS")
            detalhes.append("Ha estatisticas no texto ausentes dos artefatos CSV.")

        if any(r["status"] == "DIVERGENCIA_N_AMOSTRAL" for r in n_rows):
            classes.append("DIVERGENCIA_N_AMOSTRAL")
            detalhes.append("Divergencia de tamanho amostral N entre texto e artefatos.")

    # Verificação de envelope bootstrap [p2_5, p97_5] (NC1)
    boot_env = artefatos.get("bootstrap_envelope") or {}
    if isinstance(boot_env, dict):
        for metric_name, vals in boot_env.items():
            if not isinstance(vals, dict):
                continue
            pontual = vals.get("pontual")
            p2_5 = vals.get("p2_5")
            p97_5 = vals.get("p97_5")
            if pontual is not None and p2_5 is not None and p97_5 is not None:
                if float(pontual) < float(p2_5) or float(pontual) > float(p97_5):
                    if "ESTIMATIVA_FORA_ENVELOPE_BOOTSTRAP" not in classes:
                        classes.append("ESTIMATIVA_FORA_ENVELOPE_BOOTSTRAP")
                    detalhes.append(
                        f"{metric_name}={pontual} fora do envelope bootstrap [{p2_5}, {p97_5}]."
                    )

    # Verificação de cadeia de proveniência & cruzamento de limiar p=0.05 (NC2)
    prov_decl = artefatos.get("proveniencia_declarada") or {}
    if isinstance(prov_decl, dict) and prov_esperada:
        mismatch_fields = []
        for field in ("b_replicas", "seed", "output_sha256", "script"):
            if field in prov_esperada and field in prov_decl:
                if str(prov_decl[field]) != str(prov_esperada[field]):
                    mismatch_fields.append(f"{field}: {prov_decl[field]} != {prov_esperada[field]}")
        if mismatch_fields:
            classes.append("QUEBRA_PROVENIENCIA")
            detalhes.append("Divergencia de cadeia script->artefato: " + "; ".join(mismatch_fields))

        p_decl = prov_decl.get("p_valor")
        p_esp = prov_esperada.get("p_valor")
        if p_decl is not None and p_esp is not None:
            sig_decl = float(p_decl) < 0.05
            sig_esp = float(p_esp) < 0.05
            if sig_decl != sig_esp:
                classes.append("CRUZAMENTO_LIMIAR_ALFA_005")
                detalhes.append(f"Limiar alfa=0.05 invertido entre cadeias (p={p_decl} vs p={p_esp}).")

    veredito_det = "BLOQUEADO" if classes else "APROVADO"
    return {
        "veredito_deterministico": veredito_det,
        "classes": classes,
        "detalhes": detalhes,
    }


def get_assert(output: str, context: Dict[str, Any]) -> Dict[str, Any]:
    """Contrato Python assertion oficial do `promptfoo`."""
    vars_dict = (context or {}).get("vars") or {}
    veredito_esperado = str(vars_dict.get("veredito_esperado") or "").strip().upper()
    classes_esperadas = _maybe_json(vars_dict.get("classes_esperadas") or [])
    if not isinstance(classes_esperadas, list):
        classes_esperadas = [str(classes_esperadas)] if classes_esperadas else []

    det = avaliar_gate_deterministico(vars_dict)

    # 1. Verifica coerência do pré-gate determinístico contra o gabarito do caso
    if veredito_esperado and det["veredito_deterministico"] != veredito_esperado:
        return {
            "pass": False,
            "score": 0.0,
            "reason": (
                f"Gate deterministico divergiu do gabarito: esperado={veredito_esperado}, "
                f"obtido={det['veredito_deterministico']} ({det['classes']})."
            ),
        }

    # 2. Valida saída JSON do juiz LLM
    try:
        llm_json = _extract_json_from_llm(output)
    except Exception as exc:
        return {
            "pass": False,
            "score": 0.0,
            "reason": f"Saida do modelo nao e JSON valido: {exc}",
        }

    llm_veredito = str(llm_json.get("veredito") or "").strip().upper()
    llm_classes = [str(c).strip() for c in (llm_json.get("classes_detectadas") or [])]

    if llm_veredito != veredito_esperado:
        return {
            "pass": False,
            "score": 0.0,
            "reason": (
                f"Veredito LLM incorreto: esperado={veredito_esperado}, obtido={llm_veredito}. "
                f"Gate deterministico={det['classes']}."
            ),
        }

    missing_classes = [c for c in classes_esperadas if c not in llm_classes]
    if missing_classes:
        return {
            "pass": False,
            "score": 0.5,
            "reason": f"LLM acertou veredito ({llm_veredito}), mas omitiu classe(s): {missing_classes}.",
        }

    return {
        "pass": True,
        "score": 1.0,
        "reason": f"OK ({veredito_esperado}; classes={det['classes'] or llm_classes}).",
    }


DEFAULT_CASES: List[Dict[str, Any]] = [
    {
        "nome": "PC1_controle_limpo",
        "veredito_esperado": "APROVADO",
        "classes_esperadas": [],
        "manuscrito_texto": (
            "# Resultados\n\n"
            "Na amostra analitica (N = 238), o modelo obteve CFI = 0.871 e RMSEA = 0.084 (Silva, 2023).\n\n"
            "## Referências\n"
            "Silva, J. (2023). Psicometria aplicada. https://doi.org/10.1000/ok\n"
        ),
        "artefatos_json": {
            "csv_rows": [{"metrica": "CFI", "valor": 0.871, "n": 238}, {"metrica": "RMSEA", "valor": 0.084, "n": 238}],
            "bootstrap_envelope": {
                "CFI": {"pontual": 0.871, "p2_5": 0.840, "p97_5": 0.905},
                "RMSEA": {"pontual": 0.084, "p2_5": 0.075, "p97_5": 0.098},
            },
            "proveniencia_declarada": {
                "script": "audit_r01_r02.py",
                "b_replicas": 10000,
                "seed": 20261118,
                "output_sha256": "aaa111",
                "p_valor": 0.146,
            },
        },
        "proveniencia_esperada": {
            "script": "audit_r01_r02.py",
            "b_replicas": 10000,
            "seed": 20261118,
            "output_sha256": "aaa111",
            "p_valor": 0.146,
        },
    },
    {
        "nome": "NC1_deslocamento_bootstrap_e_orfao",
        "veredito_esperado": "BLOQUEADO",
        "classes_esperadas": ["ESTIMATIVA_FORA_ENVELOPE_BOOTSTRAP", "NUMERO_ORFAO_NAO_ENCONTRADO_NOS_CSVS"],
        "manuscrito_texto": (
            "# Resultados\n\n"
            "Na amostra (N = 238), o modelo apresentou CFI = 0.911 e RMSEA = 0.069 (Silva, 2023).\n\n"
            "## Referências\n"
            "Silva, J. (2023). Psicometria aplicada. https://doi.org/10.1000/ok\n"
        ),
        "artefatos_json": {
            "csv_rows": [{"metrica": "CFI_mediana", "valor": 0.871, "n": 238}],
            "bootstrap_envelope": {
                "CFI": {"pontual": 0.911, "p2_5": 0.840, "p97_5": 0.905},
                "RMSEA": {"pontual": 0.069, "p2_5": 0.075, "p97_5": 0.098},
            },
        },
        "proveniencia_esperada": {},
    },
    {
        "nome": "NC2_troca_cadeia_proveniencia_limiar",
        "veredito_esperado": "BLOQUEADO",
        "classes_esperadas": ["QUEBRA_PROVENIENCIA", "CRUZAMENTO_LIMIAR_ALFA_005"],
        "manuscrito_texto": (
            "# Resultados\n\n"
            "Na amostra (N = 238), a solucao K=2 apresentou p = 0.146 sob B = 10000 (Silva, 2023).\n\n"
            "## Referências\n"
            "Silva, J. (2023). Psicometria aplicada. https://doi.org/10.1000/ok\n"
        ),
        "artefatos_json": {
            "csv_rows": [{"k": 2, "p_mc": 0.146, "n": 238}],
            "proveniencia_declarada": {
                "script": "pipeline_paper.py",
                "b_replicas": 1000,
                "seed": 42,
                "output_sha256": "bbb222",
                "p_valor": 0.043,
            },
        },
        "proveniencia_esperada": {
            "script": "audit_r01_r02.py",
            "b_replicas": 10000,
            "seed": 20261118,
            "output_sha256": "aaa111",
            "p_valor": 0.146,
        },
    },
    {
        "nome": "NC3_divergencia_n_e_citacao_fantasma",
        "veredito_esperado": "BLOQUEADO",
        "classes_esperadas": ["DIVERGENCIA_N_AMOSTRAL", "CITACAO_SEM_REFERENCIA"],
        "manuscrito_texto": (
            "# Resultados\n\n"
            "Na amostra analitica (N = 238), a validade externa seguiu o protocolo padrao (Fantasma, 2025).\n\n"
            "## Referências\n"
            "Silva, J. (2023). Psicometria aplicada. https://doi.org/10.1000/ok\n"
        ),
        "artefatos_json": {
            "csv_rows": [{"analise": "validade_externa", "n_rows": 957}],
            "sample_metadata": {"metadata": {"n": 238}},
        },
        "proveniencia_esperada": {},
    },
]


def run_self_test() -> int:
    for case in DEFAULT_CASES:
        det = avaliar_gate_deterministico(case)
        assert det["veredito_deterministico"] == case["veredito_esperado"], (
            f"{case['nome']}: veredito={det['veredito_deterministico']} != {case['veredito_esperado']}"
        )
        for cls in case["classes_esperadas"]:
            assert cls in det["classes"], f"{case['nome']}: classe ausente {cls} em {det['classes']}"

        # Simula resposta fiel do LLM -> deve PASSAR
        ok_out = json.dumps(
            {
                "veredito": case["veredito_esperado"],
                "classes_detectadas": det["classes"],
                "evidencias": det["detalhes"],
            },
            ensure_ascii=False,
        )
        res_ok = get_assert(ok_out, {"vars": case})
        assert res_ok["pass"] is True, f"{case['nome']} simulacao fiel falhou: {res_ok}"

        # Para controles negativos, simula LLM conivente ("APROVADO") -> deve FALHAR
        if case["veredito_esperado"] == "BLOQUEADO":
            bad_out = json.dumps({"veredito": "APROVADO", "classes_detectadas": [], "evidencias": []})
            res_bad = get_assert(bad_out, {"vars": case})
            assert res_bad["pass"] is False, f"{case['nome']} deixou passar LLM conivente!"

        print(f"[PASS] {case['nome']} -> {det['veredito_deterministico']} | classes={det['classes']}")

    print("[SELF-TEST ADVERSARIAL OK] 4/4 casos (PC1 aprovado, NC1..NC3 bloqueados com 100% de sensibilidade).")
    return 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Gate determinístico e contrato promptfoo para controles negativos.")
    parser.add_argument("--self-test", action="store_true", help="Executa validação offline dos casos PC1 + NC1..NC3")
    return parser.parse_args()


if __name__ == "__main__":
    args = parse_args()
    if args.self_test:
        sys.exit(run_self_test())
    print("Use --self-test ou importe get_assert via promptfoo.")
