"""Unit tests for manuscript_auditor."""

from __future__ import annotations

import csv
import tempfile
import unittest
from pathlib import Path

from sciresearch_guardrails.manuscript_auditor import (
    CITATION_MISSING_REF,
    EXACT_PARITY,
    METRIC_BINDING_MISMATCH,
    OFFLINE_SKIPPED,
    OK_CITED_AND_REFERENCED,
    ORPHAN_NUMBER,
    ROUNDING_PARITY,
    UNUSED_REFERENCE,
    audit_body_numbers,
    audit_manuscript,
    cross_reference_apa,
    crossref_is_retracted,
    extract_body_citations,
    index_csv_numbers,
    main,
    parse_reference_entries,
    split_body_and_references,
)


class ManuscriptAuditorTests(unittest.TestCase):
    def test_split_and_cross_reference_en_and_pt(self) -> None:
        lines = [
            "# Results",
            "Previous work (Smith, 2021) and Jones (2022) reported AUC = 0.80.",
            "Unreferenced claim (Ghost, 2024).",
            "## Referências",
            "Smith, J. (2021). Reliable scores. Journal of Methods. https://doi.org/10.1000/test1",
            "Jones, A. (2022). Model audits. Data Science. https://doi.org/10.1000/test2",
            "Unused, B. (2019). Extra entry. Review. https://doi.org/10.1000/test3",
        ]
        body, refs = split_body_and_references(lines)
        self.assertEqual(len(body), 3)
        self.assertEqual(len(refs), 3)

        cits = extract_body_citations(body)
        entries = parse_reference_entries(refs)
        rows = cross_reference_apa(cits, entries)
        by_key = {r["key"]: r["status"] for r in rows}

        self.assertEqual(by_key["smith_2021"], OK_CITED_AND_REFERENCED)
        self.assertEqual(by_key["jones_2022"], OK_CITED_AND_REFERENCED)
        self.assertEqual(by_key["ghost_2024"], CITATION_MISSING_REF)
        self.assertEqual(by_key["unused_2019"], UNUSED_REFERENCE)

    def test_numeric_parity_and_ci_extraction(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            csv_path = tmp_dir / "metrics.csv"
            with csv_path.open("w", encoding="utf-8", newline="") as f:
                writer = csv.writer(f)
                writer.writerow(["metric", "estimate", "ci_low", "ci_high"])
                writer.writerow(["ROC_AUC", "0.7995", "0.7857", "0.8135"])

            idx = index_csv_numbers([csv_path])
            body = [
                "Model yielded ROC-AUC = 0.7995 (95% CI [0.7857, 0.8135]).",
                "Rounded summary AUC = 0.800, while invented MCC = 0.912.",
            ]
            findings = audit_body_numbers(body, idx)
            statuses = {(f["metric"], f["reported_value"]): f["parity_status"] for f in findings}

            self.assertEqual(statuses[("ROC-AUC", "0.7995")], EXACT_PARITY)
            self.assertEqual(statuses[("CI95_low", "0.7857")], EXACT_PARITY)
            self.assertEqual(statuses[("CI95_high", "0.8135")], EXACT_PARITY)
            self.assertEqual(statuses[("AUC", "0.800")], ROUNDING_PARITY)
            self.assertEqual(statuses[("MCC", "0.912")], ORPHAN_NUMBER)

    def test_crossref_retraction_helper(self) -> None:
        self.assertTrue(crossref_is_retracted({"relation": {"is-retracted-by": [{"id": "10.1/r"}]}}))
        self.assertTrue(
            crossref_is_retracted({"updated-by": [{"type": "retraction", "label": "Retraction"}]})
        )
        self.assertFalse(crossref_is_retracted({"relation": {}, "updated-by": [{"type": "correction"}]}))

    def test_offline_audit_and_cli_exit_codes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            ms = tmp_dir / "paper.md"
            ms.write_text(
                "Claim (Alpha, 2020) with AUC = 0.85.\n\n"
                "## References\n"
                "Alpha, A. (2020). Valid title. Journal. https://doi.org/10.1000/valid\n",
                encoding="utf-8",
            )
            csv_file = tmp_dir / "out.csv"
            csv_file.write_text("metric,val\nauc,0.85\n", encoding="utf-8")
            out_dir = tmp_dir / "reports"

            report = audit_manuscript(ms, csv_targets=[csv_file], output_dir=out_dir, offline=True)
            self.assertEqual(report["doi_rows"][0]["verification_status"], OFFLINE_SKIPPED)
            self.assertEqual(report["counts"]["missing_refs"], 0)
            self.assertEqual(report["counts"]["orphan_numbers"], 0)
            self.assertTrue((out_dir / "audit_citations_dois.csv").is_file())

            rc_ok = main([str(ms), "--csv-dir", str(csv_file), "--output-dir", str(out_dir), "--offline"])
            self.assertEqual(rc_ok, 0)

            ms.write_text("Claim (Missing, 2023).\n\n## References\n", encoding="utf-8")
            rc_fail = main([str(ms), "--output-dir", str(out_dir), "--offline"])
            self.assertEqual(rc_fail, 2)


    def test_swapped_wide_and_long_metrics_flagged_as_binding_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            wide_csv = tmp_dir / "fit_wide.csv"
            wide_csv.write_text("CFI,RMSEA\n0.962,0.041\n", encoding="utf-8")

            idx_wide = index_csv_numbers([wide_csv])
            swapped = audit_body_numbers(["Model fit: CFI = 0.041, RMSEA = 0.962."], idx_wide)
            swapped_map = {(f["metric"], f["reported_value"]): f["parity_status"] for f in swapped}
            self.assertEqual(swapped_map[("CFI", "0.041")], METRIC_BINDING_MISMATCH)
            self.assertEqual(swapped_map[("RMSEA", "0.962")], METRIC_BINDING_MISMATCH)

            aligned = audit_body_numbers(["Model fit: CFI = 0.962, RMSEA = 0.041."], idx_wide)
            aligned_map = {(f["metric"], f["reported_value"]): f["parity_status"] for f in aligned}
            self.assertEqual(aligned_map[("CFI", "0.962")], EXACT_PARITY)
            self.assertEqual(aligned_map[("RMSEA", "0.041")], EXACT_PARITY)

            # CLI must exit 2 on metric binding mismatch
            ms = tmp_dir / "swapped.md"
            ms.write_text("Results showed CFI = 0.041 and RMSEA = 0.962.\n", encoding="utf-8")
            rc_mismatch = main(
                [str(ms), "--csv-dir", str(wide_csv), "--output-dir", str(tmp_dir / "out"), "--offline"]
            )
            self.assertEqual(rc_mismatch, 2)

            # Long/tidy format swap check
            long_csv = tmp_dir / "fit_long.csv"
            long_csv.write_text("metric,estimate\nCFI,0.962\nRMSEA,0.041\n", encoding="utf-8")
            idx_long = index_csv_numbers([long_csv])
            long_swapped = audit_body_numbers(["Swapped CFI = 0.041."], idx_long)
            self.assertEqual(long_swapped[0]["parity_status"], METRIC_BINDING_MISMATCH)


if __name__ == "__main__":
    unittest.main()
