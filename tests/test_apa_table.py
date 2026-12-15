"""Unit tests for apa_table CSV to APA 7 DOCX and Markdown conversion."""

from __future__ import annotations

import csv
import tempfile
import unittest
from pathlib import Path

from sciresearch_guardrails.apa_table import build_apa_markdown, main, prepare_table, write_apa_docx
from sciresearch_guardrails.docx_xml import validate_ooxml_package


class ApaTableTests(unittest.TestCase):
    def test_prepare_merge_ci_and_write_outputs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            csv_path = tmp_dir / "summary.csv"
            with csv_path.open("w", encoding="utf-8", newline="") as f:
                writer = csv.writer(f)
                writer.writerow(["model", "roc_auc", "ci_low", "ci_high", "p_value", "n"])
                writer.writerow(["Ridge", "0.8123", "0.781", "0.842", "0.0002", "300"])

            headers, rows, is_num = prepare_table(
                csv_path=csv_path,
                decimals=3,
                decimal_sep="dot",
                no_leading_zero=True,
                merge_ci=True,
            )
            self.assertEqual(headers, ["Model", "AUC", "95% CI", "p", "n"])
            self.assertEqual(rows[0], ["Ridge", ".812", "[0.781, 0.842]", "< .001", "300"])
            self.assertEqual(is_num, [False, True, True, True, True])

            docx_out = tmp_dir / "table1.docx"
            write_apa_docx(
                docx_path=docx_out,
                number_label="Table 1",
                title="Model evaluation",
                note="Out-of-fold estimates.",
                headers=headers,
                rows=rows,
                is_numeric_col=is_num,
            )
            ok, errs = validate_ooxml_package(docx_out)
            self.assertTrue(ok, msg=str(errs))

            md = build_apa_markdown(
                "Table 1", "Model evaluation", "Out-of-fold estimates.", headers, rows, is_num
            )
            self.assertIn("**Table 1**", md)
            self.assertIn("*p*", md)
            self.assertIn("*Note.* Out-of-fold estimates.", md)

            rc = main(
                [str(csv_path), "--output-dir", str(tmp_dir), "--decimal", "comma", "--no-leading-zero"]
            )
            self.assertEqual(rc, 0)
            self.assertTrue((tmp_dir / "summary_apa7.docx").is_file())
            self.assertTrue((tmp_dir / "summary_apa7.md").is_file())


if __name__ == "__main__":
    unittest.main()
