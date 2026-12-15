"""Deterministic APA 7 table generator from CSV results into pure OOXML DOCX and Markdown."""

from __future__ import annotations

import argparse
import csv
import math
import re
import sys
import zipfile
from pathlib import Path

from lxml import etree

from sciresearch_guardrails.docx_xml import validate_ooxml_package

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
XML_NS = "http://www.w3.org/XML/1998/namespace"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
CONTENT_TYPES_NS = "http://schemas.openxmlformats.org/package/2006/content-types"

W_TAG = f"{{{W_NS}}}"
XML_SPACE = f"{{{XML_NS}}}space"

INT_COLS = {"n", "rep", "n_bootstrap", "n_valid", "missing_n", "outliers_iqr_n", "outliers_mad_n", "n_total"}
P_VALUE_COLS = {"p", "p_value", "p_normality", "p_levene", "p_gauss", "p_copula"}
NO_LEADING_ZERO_COLS = P_VALUE_COLS | {
    "r",
    "roc_auc",
    "pr_auc",
    "auc",
    "brier",
    "brier_score",
    "ece",
    "ece_calibration",
    "mcc",
    "matthews_mcc",
    "rank_biserial_r",
    "balanced_accuracy",
    "alpha",
    "omega",
    "cfi",
    "tli",
    "rmsea",
    "srmr",
    "sensitivity_tpr",
    "fpr",
    "ppr",
    "prevalence",
}
STAT_ITALIC_TOKENS = {"M", "SD", "DP", "n", "N", "p", "r", "d", "g", "t", "F", "R²", "α", "ω"}

HEADER_FRIENDLY = {
    "model": "Model",
    "modelo": "Model",
    "metric": "Metric",
    "metrica": "Metric",
    "oof_estimate": "OOF Estimate",
    "estimativa_oof": "OOF Estimate",
    "subgroup": "Subgroup",
    "subgrupo": "Subgroup",
    "n": "n",
    "prevalence": "Prevalence",
    "roc_auc": "AUC",
    "brier_score": "Brier",
    "ece": "ECE",
    "ece_calibration": "ECE",
    "balanced_accuracy": "Balanced Acc.",
    "matthews_mcc": "MCC",
    "mcc": "MCC",
    "rank_biserial_r": "r (rb)",
    "mean": "M",
    "sd": "SD",
    "p": "p",
    "p_value": "p",
    "n_bootstrap": "Bootstrap (B)",
}


def _w(name: str) -> str:
    return f"{W_TAG}{name}"


def _try_float(raw: str) -> float | None:
    s = (raw or "").strip()
    if not s or s.lower() in {"nan", "na", "none", "null", "inf", "-inf"}:
        return None
    s_norm = s.replace(",", ".")
    try:
        val = float(s_norm)
        if math.isnan(val) or math.isinf(val):
            return None
        return val
    except ValueError:
        return None


def _is_integer_value(raw: str, col_name: str, val: float) -> bool:
    if col_name.lower() in INT_COLS:
        return abs(val - round(val)) < 1e-9
    return bool(re.fullmatch(r"[-+]?\d+", raw.strip()))


def _format_number(
    raw: str,
    col_name: str,
    decimals: int,
    decimal_sep: str,
    no_leading_zero: bool,
) -> tuple[str, bool]:
    s = (raw or "").strip()
    if not s or s.lower() in {"nan", "na", "none", "null"}:
        return "—", False

    val = _try_float(s)
    if val is None:
        return s, False

    col_l = col_name.lower()
    sep = "," if decimal_sep == "comma" else "."

    if _is_integer_value(s, col_l, val):
        return str(int(round(val))), True

    if col_l in P_VALUE_COLS and val < 0.001:
        return f"< {sep}001", True

    formatted = f"{val:.{decimals}f}"
    if no_leading_zero and col_l in NO_LEADING_ZERO_COLS and abs(val) < 1.0:
        if formatted.startswith("0."):
            formatted = formatted[1:]
        elif formatted.startswith("-0."):
            formatted = "-" + formatted[2:]

    if decimal_sep == "comma":
        formatted = formatted.replace(".", ",")

    return formatted, True


def _detect_ci_pairs(headers: list[str]) -> list[tuple[str, str, str]]:
    pairs: list[tuple[str, str, str]] = []
    used: set[str] = set()
    header_set = set(headers)

    for col in headers:
        if col in used:
            continue
        col_l = col.lower()
        sup_cand: str | None = None
        out_label = "95% CI"

        if col_l == "ic95_inf" and "ic95_sup" in header_set:
            sup_cand = "ic95_sup"
        elif col_l.endswith("_ic95_inf"):
            prefix = col[:-9]
            cand = f"{prefix}_ic95_sup"
            if cand in header_set:
                sup_cand = cand
                friendly = HEADER_FRIENDLY.get(prefix.lower(), prefix)
                out_label = f"{friendly} 95% CI"
        elif col_l.endswith("_ci_low") or col_l == "ci_low":
            cand = col[:-3] + "high"
            if cand in header_set:
                sup_cand = cand
                prefix = col[:-7] if col_l.endswith("_ci_low") else ""
                out_label = f"{prefix} 95% CI".strip()

        if sup_cand and sup_cand not in used:
            pairs.append((col, sup_cand, out_label))
            used.add(col)
            used.add(sup_cand)

    return pairs


def prepare_table(
    csv_path: Path,
    decimals: int = 3,
    decimal_sep: str = "dot",
    no_leading_zero: bool = False,
    merge_ci: bool = True,
) -> tuple[list[str], list[list[str]], list[bool]]:
    """Parse a CSV file and format APA 7 headers, cells, and numeric column flags."""
    if not csv_path.is_file():
        raise FileNotFoundError(f"CSV file not found: {csv_path}")

    with csv_path.open("r", encoding="utf-8-sig", errors="replace", newline="") as f:
        reader = csv.DictReader(f)
        orig_headers = list(reader.fieldnames or [])
        raw_rows = list(reader)

    if not orig_headers:
        raise ValueError(f"CSV has no header row: {csv_path}")

    ci_pairs = _detect_ci_pairs(orig_headers) if merge_ci else []
    ci_inf_map = {inf_c: (sup_c, label) for inf_c, sup_c, label in ci_pairs}
    ci_sup_skip = {sup_c for _, sup_c, _ in ci_pairs}

    out_headers: list[str] = []
    col_specs: list[tuple[str, str, str | None]] = []
    for col in orig_headers:
        if col in ci_sup_skip:
            continue
        if col in ci_inf_map:
            sup_c, label = ci_inf_map[col]
            out_headers.append(label)
            col_specs.append(("ci", col, sup_c))
        else:
            out_headers.append(HEADER_FRIENDLY.get(col.lower(), col))
            col_specs.append(("single", col, None))

    formatted_rows: list[list[str]] = []
    numeric_votes = [0] * len(col_specs)
    ci_sep = "; " if decimal_sep == "comma" else ", "

    for row in raw_rows:
        row_vals: list[str] = []
        for idx, (kind, c1, c2) in enumerate(col_specs):
            if kind == "ci" and c2 is not None:
                f1, num1 = _format_number(row.get(c1, ""), c1, decimals, decimal_sep, no_leading_zero)
                f2, num2 = _format_number(row.get(c2, ""), c2, decimals, decimal_sep, no_leading_zero)
                if not num1 or not num2:
                    row_vals.append("—")
                else:
                    row_vals.append(f"[{f1}{ci_sep}{f2}]")
                    numeric_votes[idx] += 1
            else:
                f_val, is_num = _format_number(row.get(c1, ""), c1, decimals, decimal_sep, no_leading_zero)
                row_vals.append(f_val)
                if is_num:
                    numeric_votes[idx] += 1
        formatted_rows.append(row_vals)

    is_numeric_col = [v > (len(raw_rows) * 0.5) if raw_rows else False for v in numeric_votes]
    return out_headers, formatted_rows, is_numeric_col


def _make_run(
    text: str,
    font_name: str,
    bold: bool = False,
    italic: bool = False,
    sz_half_pt: str = "24",
) -> etree._Element:
    run = etree.Element(_w("r"))
    rpr = etree.SubElement(run, _w("rPr"))
    rfonts = etree.SubElement(rpr, _w("rFonts"))
    rfonts.set(_w("ascii"), font_name)
    rfonts.set(_w("hAnsi"), font_name)
    rfonts.set(_w("cs"), font_name)
    if bold:
        etree.SubElement(rpr, _w("b"))
    if italic:
        etree.SubElement(rpr, _w("i"))
    sz = etree.SubElement(rpr, _w("sz"))
    sz.set(_w("val"), sz_half_pt)
    sz_cs = etree.SubElement(rpr, _w("szCs"))
    sz_cs.set(_w("val"), sz_half_pt)

    t = etree.SubElement(run, _w("t"))
    t.set(XML_SPACE, "preserve")
    t.text = text
    return run


def _append_header_runs(p_el: etree._Element, header_text: str, font_name: str) -> None:
    tokens = re.split(r"(\b(?:M|SD|DP|n|N|p|r|d|g|t|F)\b|R²|α|ω)", header_text)
    for tok in tokens:
        if not tok:
            continue
        is_stat = tok in STAT_ITALIC_TOKENS
        p_el.append(_make_run(tok, font_name=font_name, bold=False, italic=is_stat, sz_half_pt="22"))


def _set_cell_border(tcpr: etree._Element, edge: str, val: str, sz: str | None = None) -> None:
    borders = tcpr.find(_w("tcBorders"))
    if borders is None:
        borders = etree.SubElement(tcpr, _w("tcBorders"))
    el = etree.SubElement(borders, _w(edge))
    el.set(_w("val"), val)
    if sz is not None:
        el.set(_w("sz"), sz)
        el.set(_w("space"), "0")
        el.set(_w("color"), "000000")


def _build_apa_docx_bytes(
    number_label: str,
    title: str,
    note: str | None,
    headers: list[str],
    rows: list[list[str]],
    is_numeric_col: list[bool],
    font_name: str,
    note_label: str,
) -> bytes:
    nsmap = {"w": W_NS}
    doc = etree.Element(_w("document"), nsmap=nsmap)
    body = etree.SubElement(doc, _w("body"))

    p_num = etree.SubElement(body, _w("p"))
    ppr_num = etree.SubElement(p_num, _w("pPr"))
    sp_num = etree.SubElement(ppr_num, _w("spacing"))
    sp_num.set(_w("after"), "80")
    p_num.append(_make_run(number_label, font_name=font_name, bold=True, italic=False, sz_half_pt="24"))

    p_tit = etree.SubElement(body, _w("p"))
    ppr_tit = etree.SubElement(p_tit, _w("pPr"))
    sp_tit = etree.SubElement(ppr_tit, _w("spacing"))
    sp_tit.set(_w("after"), "120")
    p_tit.append(_make_run(title, font_name=font_name, bold=False, italic=True, sz_half_pt="24"))

    tbl = etree.SubElement(body, _w("tbl"))
    tbl_pr = etree.SubElement(tbl, _w("tblPr"))
    tbl_w = etree.SubElement(tbl_pr, _w("tblW"))
    tbl_w.set(_w("w"), "5000")
    tbl_w.set(_w("type"), "pct")

    tbl_borders = etree.SubElement(tbl_pr, _w("tblBorders"))
    for edge, val, sz in (
        ("top", "single", "8"),
        ("bottom", "single", "8"),
        ("left", "none", None),
        ("right", "none", None),
        ("insideH", "none", None),
        ("insideV", "none", None),
    ):
        b_el = etree.SubElement(tbl_borders, _w(edge))
        b_el.set(_w("val"), val)
        if sz is not None:
            b_el.set(_w("sz"), sz)
            b_el.set(_w("space"), "0")
            b_el.set(_w("color"), "000000")

    tbl_grid = etree.SubElement(tbl, _w("tblGrid"))
    col_w = str(max(900, 9360 // max(1, len(headers))))
    for _ in headers:
        gc = etree.SubElement(tbl_grid, _w("gridCol"))
        gc.set(_w("w"), col_w)

    tr_head = etree.SubElement(tbl, _w("tr"))
    tr_pr_h = etree.SubElement(tr_head, _w("trPr"))
    etree.SubElement(tr_pr_h, _w("tblHeader"))
    etree.SubElement(tr_pr_h, _w("cantSplit"))

    for col_idx, h_text in enumerate(headers):
        tc = etree.SubElement(tr_head, _w("tc"))
        tc_pr = etree.SubElement(tc, _w("tcPr"))
        _set_cell_border(tc_pr, "bottom", "single", "6")
        p_cell = etree.SubElement(tc, _w("p"))
        p_pr = etree.SubElement(p_cell, _w("pPr"))
        jc = etree.SubElement(p_pr, _w("jc"))
        jc.set(_w("val"), "right" if is_numeric_col[col_idx] else "left")
        _append_header_runs(p_cell, h_text, font_name=font_name)

    for row in rows:
        tr = etree.SubElement(tbl, _w("tr"))
        tr_pr = etree.SubElement(tr, _w("trPr"))
        etree.SubElement(tr_pr, _w("cantSplit"))
        for col_idx, val_text in enumerate(row):
            tc = etree.SubElement(tr, _w("tc"))
            etree.SubElement(tc, _w("tcPr"))
            p_cell = etree.SubElement(tc, _w("p"))
            p_pr = etree.SubElement(p_cell, _w("pPr"))
            jc = etree.SubElement(p_pr, _w("jc"))
            jc.set(_w("val"), "right" if is_numeric_col[col_idx] else "left")
            p_cell.append(_make_run(val_text, font_name=font_name, bold=False, italic=False, sz_half_pt="22"))

    if note:
        p_note = etree.SubElement(body, _w("p"))
        ppr_n = etree.SubElement(p_note, _w("pPr"))
        sp_n = etree.SubElement(ppr_n, _w("spacing"))
        sp_n.set(_w("before"), "100")
        p_note.append(
            _make_run(f"{note_label.strip()} ", font_name=font_name, bold=False, italic=True, sz_half_pt="20")
        )
        p_note.append(_make_run(note.strip(), font_name=font_name, bold=False, italic=False, sz_half_pt="20"))

    sect_pr = etree.SubElement(body, _w("sectPr"))
    pg_sz = etree.SubElement(sect_pr, _w("pgSz"))
    pg_sz.set(_w("w"), "12240")
    pg_sz.set(_w("h"), "15840")
    pg_mar = etree.SubElement(sect_pr, _w("pgMar"))
    for side in ("top", "right", "bottom", "left"):
        pg_mar.set(_w(side), "1440")

    return etree.tostring(doc, xml_declaration=True, encoding="UTF-8", standalone=True)


def write_apa_docx(
    docx_path: Path,
    number_label: str,
    title: str,
    note: str | None,
    headers: list[str],
    rows: list[list[str]],
    is_numeric_col: list[bool],
    font_name: str = "Times New Roman",
    note_label: str = "Note.",
) -> None:
    """Write an APA 7 formatted table to a pure OOXML .docx package and validate it."""
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Types xmlns="{CONTENT_TYPES_NS}">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        '<Override PartName="/word/styles.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
        "</Types>"
    ).encode()

    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Relationships xmlns="{REL_NS}">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="word/document.xml"/>'
        "</Relationships>"
    ).encode()

    doc_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Relationships xmlns="{REL_NS}">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" '
        'Target="styles.xml"/>'
        "</Relationships>"
    ).encode()

    styles_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:styles xmlns:w="{W_NS}">'
        '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style>'
        "</w:styles>"
    ).encode()

    doc_bytes = _build_apa_docx_bytes(
        number_label=number_label,
        title=title,
        note=note,
        headers=headers,
        rows=rows,
        is_numeric_col=is_numeric_col,
        font_name=font_name,
        note_label=note_label,
    )

    docx_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(docx_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", root_rels)
        zf.writestr("word/_rels/document.xml.rels", doc_rels)
        zf.writestr("word/styles.xml", styles_xml)
        zf.writestr("word/document.xml", doc_bytes)

    ok, errs = validate_ooxml_package(docx_path)
    if not ok:
        raise RuntimeError(f"OOXML validation failed for generated APA table: {errs}")


def build_apa_markdown(
    number_label: str,
    title: str,
    note: str | None,
    headers: list[str],
    rows: list[list[str]],
    is_numeric_col: list[bool],
    note_label: str = "Note.",
) -> str:
    """Render an APA 7 table in Markdown format."""

    def md_header(h: str) -> str:
        return re.sub(r"\b(M|SD|DP|n|N|p|r|d|g|t|F)\b", r"*\1*", h)

    lines: list[str] = [f"**{number_label}**", "", f"*{title}*", ""]
    lines.append("| " + " | ".join(md_header(h) for h in headers) + " |")
    aligns = ["---:" if is_num else ":---" for is_num in is_numeric_col]
    lines.append("| " + " | ".join(aligns) + " |")
    for row in rows:
        lines.append("| " + " | ".join(val.replace("|", "\\|") for val in row) + " |")
    if note:
        lines.extend(["", f"*{note_label.strip()}* {note.strip()}"])
    return "\n".join(lines) + "\n"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Convert statistical CSV output into APA 7 DOCX and Markdown tables."
    )
    parser.add_argument("csv_input", help="Path to input CSV file")
    parser.add_argument("--number", default="Table 1", help="Table label (e.g., Table 1)")
    parser.add_argument("--title", default=None, help="Descriptive table title")
    parser.add_argument("--note", default=None, help="Table note text")
    parser.add_argument("--note-label", default="Note.", help="Table note prefix (default: Note.)")
    parser.add_argument(
        "--decimals", type=int, default=3, help="Decimal places for continuous numbers (default: 3)"
    )
    parser.add_argument("--decimal", choices=["dot", "comma"], default="dot", help="Decimal separator")
    parser.add_argument("--no-leading-zero", action="store_true", help="Omit leading zero when |x| < 1")
    parser.add_argument("--no-merge-ci", action="store_true", help="Keep lower/upper CI columns separate")
    parser.add_argument("--font", default="Times New Roman", help="Word font name (default: Times New Roman)")
    parser.add_argument("--output-docx", default=None, help="Output .docx path")
    parser.add_argument("--output-md", default=None, help="Output .md path")
    parser.add_argument("--output-dir", default=None, help="Default output directory")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    csv_path = Path(args.csv_input).resolve()
    title = args.title or csv_path.stem.replace("_", " ").capitalize()

    headers, rows, is_numeric_col = prepare_table(
        csv_path=csv_path,
        decimals=args.decimals,
        decimal_sep=args.decimal,
        no_leading_zero=args.no_leading_zero,
        merge_ci=not args.no_merge_ci,
    )

    out_dir = Path(args.output_dir).resolve() if args.output_dir else csv_path.parent
    if args.output_docx is None and args.output_md is None:
        docx_out: Path | None = out_dir / f"{csv_path.stem}_apa7.docx"
        md_out: Path | None = out_dir / f"{csv_path.stem}_apa7.md"
    else:
        docx_out = Path(args.output_docx).resolve() if args.output_docx else None
        md_out = Path(args.output_md).resolve() if args.output_md else None

    if docx_out is not None:
        write_apa_docx(
            docx_path=docx_out,
            number_label=args.number,
            title=title,
            note=args.note,
            headers=headers,
            rows=rows,
            is_numeric_col=is_numeric_col,
            font_name=args.font,
            note_label=args.note_label,
        )
        print(f"[APA 7 DOCX OK] {len(rows)} rows x {len(headers)} cols -> {docx_out}")

    if md_out is not None:
        md_out.parent.mkdir(parents=True, exist_ok=True)
        md_text = build_apa_markdown(
            number_label=args.number,
            title=title,
            note=args.note,
            headers=headers,
            rows=rows,
            is_numeric_col=is_numeric_col,
            note_label=args.note_label,
        )
        md_out.write_text(md_text, encoding="utf-8", newline="\n")
        print(f"[APA 7 MD OK]   {len(rows)} rows x {len(headers)} cols -> {md_out}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
