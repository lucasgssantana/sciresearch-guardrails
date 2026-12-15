"""Unit tests for docx_xml OOXML surgery and validation."""

from __future__ import annotations

import tempfile
import unittest
import zipfile
from pathlib import Path

from lxml import etree

from sciresearch_guardrails.apa_table import write_apa_docx
from sciresearch_guardrails.docx_xml import (
    W_NS,
    apply_paragraph_patch,
    extract_paragraphs,
    index_paragraphs,
    validate_ooxml_package,
)


def _create_docx_with_complex_paragraph(dst: Path) -> None:
    write_apa_docx(
        docx_path=dst,
        number_label="Table 1",
        title="Baseline table",
        note=None,
        headers=["Model", "AUC"],
        rows=[["Ridge", "0.80"]],
        is_numeric_col=[False, True],
    )
    with zipfile.ZipFile(dst, "r") as zf:
        doc_bytes = zf.read("word/document.xml")
        entries = {info.filename: zf.read(info.filename) for info in zf.infolist()}

    root = etree.fromstring(doc_bytes)
    body = root.find(f"{{{W_NS}}}body")
    assert body is not None

    p_plain = etree.Element(f"{{{W_NS}}}p")
    bm_start = etree.SubElement(p_plain, f"{{{W_NS}}}bookmarkStart")
    bm_start.set(f"{{{W_NS}}}id", "0")
    bm_start.set(f"{{{W_NS}}}name", "sec_intro")
    run_plain = etree.SubElement(p_plain, f"{{{W_NS}}}r")
    t_plain = etree.SubElement(run_plain, f"{{{W_NS}}}t")
    t_plain.text = "Original editable text"
    bm_end = etree.SubElement(p_plain, f"{{{W_NS}}}bookmarkEnd")
    bm_end.set(f"{{{W_NS}}}id", "0")

    p_complex = etree.Element(f"{{{W_NS}}}p")
    run_c = etree.SubElement(p_complex, f"{{{W_NS}}}r")
    etree.SubElement(run_c, f"{{{W_NS}}}drawing")

    sect = body.find(f"{{{W_NS}}}sectPr")
    assert sect is not None
    idx_sect = list(body).index(sect)
    body.insert(idx_sect, p_plain)
    body.insert(idx_sect + 1, p_complex)

    entries["word/document.xml"] = etree.tostring(
        root, xml_declaration=True, encoding="UTF-8", standalone=True
    )
    with zipfile.ZipFile(dst, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)


class DocxXmlTests(unittest.TestCase):
    def test_summary_extract_apply_and_complex_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            src = tmp_dir / "sample.docx"
            _create_docx_with_complex_paragraph(src)

            ok, errs = validate_ooxml_package(src)
            self.assertTrue(ok, msg=str(errs))

            paragraphs, _, stats = index_paragraphs(src)
            self.assertGreater(stats["total_paragraphs"], 3)
            editable = [p for p in paragraphs if p["text"] == "Original editable text"][0]
            complex_p = paragraphs[-1]

            extracted = extract_paragraphs(src, range_spec=f"{editable['id']}:{editable['id']}")
            self.assertEqual(len(extracted), 1)
            self.assertEqual(extracted[0]["text"], "Original editable text")

            with self.assertRaises(RuntimeError):
                apply_paragraph_patch(src, {complex_p["id"]: "Should fail"}, dst_path=tmp_dir / "fail.docx")

            edited_path = tmp_dir / "edited.docx"
            out, count = apply_paragraph_patch(src, {editable["id"]: "Updated text"}, dst_path=edited_path)
            self.assertEqual(count, 1)
            ok2, errs2 = validate_ooxml_package(out)
            self.assertTrue(ok2, msg=str(errs2))

            with zipfile.ZipFile(out, "r") as zf:
                xml_txt = zf.read("word/document.xml").decode("utf-8")
            self.assertIn("Updated text", xml_txt)
            self.assertIn("bookmarkStart", xml_txt)

    def test_validate_detects_broken_rels(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad_docx = Path(tmp) / "broken.docx"
            write_apa_docx(
                docx_path=bad_docx,
                number_label="Table 1",
                title="T",
                note=None,
                headers=["A", "B"],
                rows=[["x", "1.0"]],
                is_numeric_col=[False, True],
            )
            with zipfile.ZipFile(bad_docx, "r") as zf:
                entries = {info.filename: zf.read(info.filename) for info in zf.infolist()}
            entries["word/_rels/document.xml.rels"] = (
                b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                b'<Relationship Id="rId9" Type="http://example.com" Target="media/missing.png"/>'
                b"</Relationships>"
            )
            with zipfile.ZipFile(bad_docx, "w") as zf:
                for k, v in entries.items():
                    zf.writestr(k, v)

            ok, errs = validate_ooxml_package(bad_docx)
            self.assertFalse(ok)
            self.assertTrue(any("Broken internal relationship" in e for e in errs))


if __name__ == "__main__":
    unittest.main()
