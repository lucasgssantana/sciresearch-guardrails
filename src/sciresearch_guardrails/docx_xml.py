"""OOXML surgery and integrity validation for large DOCX manuscripts without unpacking media."""

from __future__ import annotations

import argparse
import copy
import json
import os
import posixpath
import re
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import Any

from lxml import etree

from sciresearch_guardrails.manuscript_auditor import audit_manuscript

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
XML_NS = "http://www.w3.org/XML/1998/namespace"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"

W_TAG = f"{{{W_NS}}}"
XML_SPACE = f"{{{XML_NS}}}space"

HEADING_STYLE_RE = re.compile(r"^(?:heading\s*[1-6]|t[íi]tulo\s*[1-6]|title|subtitle)$", re.IGNORECASE)
HEADING_ID_RE = re.compile(r"^(?:Heading[1-6]|Ttulo[1-6]|Titulo[1-6]|Title|Subtitle)$", re.IGNORECASE)

COMPLEX_CHILD_TAGS = {
    f"{W_TAG}drawing",
    f"{W_TAG}pict",
    f"{W_TAG}footnoteReference",
    f"{W_TAG}endnoteReference",
    f"{W_TAG}fldChar",
}

PRESERVE_MARKER_TAGS = {
    f"{W_TAG}bookmarkStart",
    f"{W_TAG}bookmarkEnd",
    f"{W_TAG}commentRangeStart",
    f"{W_TAG}commentRangeEnd",
}


def _w(name: str) -> str:
    return f"{W_TAG}{name}"


def _format_bytes(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes / (1024 * 1024):.2f} MB"


def _parse_styles_map(zf: zipfile.ZipFile) -> dict[str, dict[str, Any]]:
    styles_map: dict[str, dict[str, Any]] = {}
    if "word/styles.xml" not in zf.namelist():
        return styles_map
    try:
        parser = etree.XMLParser(resolve_entities=False, no_network=True)
        root = etree.fromstring(zf.read("word/styles.xml"), parser=parser)
        for st in root.findall(_w("style")):
            style_id = st.get(_w("styleId"))
            if not style_id:
                continue
            name_el = st.find(_w("name"))
            style_name = name_el.get(_w("val")) if name_el is not None else style_id
            outline_el = st.find(f"{_w('pPr')}/{_w('outlineLvl')}")
            outline_lvl: int | None = None
            if outline_el is not None and outline_el.get(_w("val")) is not None:
                try:
                    outline_lvl = int(outline_el.get(_w("val")) or "")
                except ValueError:
                    outline_lvl = None
            styles_map[style_id] = {
                "name": style_name or style_id,
                "outline_lvl": outline_lvl,
            }
    except etree.XMLSyntaxError:
        return styles_map
    return styles_map


def _get_paragraph_style_info(
    p_el: etree._Element,
    styles_map: dict[str, dict[str, Any]],
) -> tuple[str, bool]:
    ppr = p_el.find(_w("pPr"))
    style_id = ""
    outline_lvl: int | None = None

    if ppr is not None:
        pstyle = ppr.find(_w("pStyle"))
        if pstyle is not None:
            style_id = pstyle.get(_w("val")) or ""
        ol_el = ppr.find(_w("outlineLvl"))
        if ol_el is not None and ol_el.get(_w("val")) is not None:
            try:
                outline_lvl = int(ol_el.get(_w("val")) or "")
            except ValueError:
                outline_lvl = None

    style_meta = styles_map.get(style_id, {})
    style_name = str(style_meta.get("name") or style_id or "Normal")
    if outline_lvl is None:
        outline_lvl = style_meta.get("outline_lvl")

    is_heading = bool(
        HEADING_STYLE_RE.match(style_name.strip())
        or HEADING_ID_RE.match(style_id.strip())
        or (outline_lvl is not None and 0 <= outline_lvl <= 5)
    )
    return style_name, is_heading


def _extract_paragraph_text(p_el: etree._Element) -> str:
    parts: list[str] = []
    for node in p_el.iter():
        tag = node.tag
        if tag == _w("t"):
            if node.text:
                parts.append(node.text)
        elif tag == _w("tab"):
            parts.append("\t")
        elif tag in (_w("br"), _w("cr")):
            parts.append("\n")
    return "".join(parts)


def index_paragraphs(
    docx_path: Path,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    """Read word/document.xml and word/styles.xml, indexing paragraphs and sections."""
    if not docx_path.is_file():
        raise FileNotFoundError(f"DOCX file not found: {docx_path}")

    with zipfile.ZipFile(docx_path, "r") as zf:
        infos = zf.infolist()
        total_zip_bytes = docx_path.stat().st_size
        media_bytes = sum(i.file_size for i in infos if i.filename.startswith("word/media/"))
        media_count = sum(1 for i in infos if i.filename.startswith("word/media/") and not i.is_dir())
        if "word/document.xml" not in zf.namelist():
            raise ValueError("Invalid DOCX: missing 'word/document.xml'.")

        doc_bytes = zf.read("word/document.xml")
        styles_map = _parse_styles_map(zf)

    parser = etree.XMLParser(remove_blank_text=False, resolve_entities=False, no_network=True)
    root = etree.fromstring(doc_bytes, parser=parser)
    p_elements = root.findall(f".//{_w('p')}")
    tbl_count = len(root.findall(f".//{_w('tbl')}"))

    paragraphs: list[dict[str, Any]] = []
    total_words = 0
    for idx, p_el in enumerate(p_elements):
        pid = f"P_{idx:04d}"
        style_name, is_heading = _get_paragraph_style_info(p_el, styles_map)
        text = _extract_paragraph_text(p_el)
        words = len(text.split())
        total_words += words
        paragraphs.append(
            {
                "id": pid,
                "index": idx,
                "style": style_name,
                "is_heading": is_heading,
                "words": words,
                "text": text,
            }
        )

    sections: list[dict[str, Any]] = []
    if paragraphs:
        current_title = "(Front Matter)"
        current_style = "Normal"
        start_idx = 0
        sec_words = 0

        for p in paragraphs:
            if p["is_heading"] and p["text"].strip():
                if p["index"] > start_idx:
                    sections.append(
                        {
                            "section": current_title,
                            "style": current_style,
                            "start_id": f"P_{start_idx:04d}",
                            "end_id": f"P_{p['index'] - 1:04d}",
                            "start_idx": start_idx,
                            "end_idx": p["index"] - 1,
                            "words": sec_words,
                        }
                    )
                current_title = p["text"].strip()
                current_style = p["style"]
                start_idx = p["index"]
                sec_words = p["words"]
            else:
                sec_words += p["words"]

        sections.append(
            {
                "section": current_title,
                "style": current_style,
                "start_id": f"P_{start_idx:04d}",
                "end_id": f"P_{paragraphs[-1]['index']:04d}",
                "start_idx": start_idx,
                "end_idx": paragraphs[-1]["index"],
                "words": sec_words,
            }
        )

    media_pct = (100.0 * media_bytes / max(1, sum(i.file_size for i in infos))) if infos else 0.0
    stats_info = {
        "file": str(docx_path),
        "zip_bytes": total_zip_bytes,
        "document_xml_bytes": len(doc_bytes),
        "media_bytes_skipped": media_bytes,
        "media_files_skipped": media_count,
        "media_pct_skipped": round(media_pct, 2),
        "total_paragraphs": len(paragraphs),
        "total_tables": tbl_count,
        "total_words": total_words,
    }
    return paragraphs, sections, stats_info


def _parse_range_spec(range_spec: str, max_idx: int) -> tuple[int, int]:
    cleaned = range_spec.upper().replace("P_", "").strip()
    if ":" not in cleaned:
        raise ValueError("Invalid --range format. Expected start:end (e.g., 0:20 or P_0010:P_0025).")
    a_str, b_str = cleaned.split(":", 1)
    start = max(0, int(a_str))
    end = min(max_idx, int(b_str))
    if end < start:
        raise ValueError(f"Invalid range: {start} > {end}")
    return start, end


def extract_paragraphs(
    docx_path: Path,
    section: str | None = None,
    range_spec: str | None = None,
) -> list[dict[str, Any]]:
    """Extract paragraphs matching a section regex or index range."""
    paragraphs, sections, _ = index_paragraphs(docx_path)
    if not paragraphs:
        return []

    if range_spec:
        s_idx, e_idx = _parse_range_spec(range_spec, len(paragraphs) - 1)
        return [p for p in paragraphs if s_idx <= p["index"] <= e_idx]
    if section:
        pattern = re.compile(section, re.IGNORECASE)
        matched_secs = [s for s in sections if pattern.search(s["section"])]
        if not matched_secs:
            raise ValueError(f"No section matched pattern '{section}'.")
        allowed_indices: set[int] = set()
        for sec in matched_secs:
            allowed_indices.update(range(sec["start_idx"], sec["end_idx"] + 1))
        return [p for p in paragraphs if p["index"] in allowed_indices]
    raise ValueError("Specify either section or range_spec.")


def _load_patch_map(patch_path: Path) -> dict[str, str]:
    raw = patch_path.read_text(encoding="utf-8-sig")
    data = json.loads(raw)
    patch_map: dict[str, str] = {}
    if isinstance(data, dict):
        for k, v in data.items():
            patch_map[str(k).strip().upper()] = str(v)
    elif isinstance(data, list):
        for item in data:
            if not isinstance(item, dict) or "id" not in item or "text" not in item:
                raise ValueError("Each item in patch list must include 'id' and 'text' keys.")
            patch_map[str(item["id"]).strip().upper()] = str(item["text"])
    else:
        raise ValueError("Patch JSON must be an object {id: text} or a list [{id, text}].")

    if not patch_map:
        raise ValueError("Patch map is empty.")
    return patch_map


def _has_complex_nodes(p_el: etree._Element) -> list[str]:
    found: list[str] = []
    for node in p_el.iter():
        if node.tag in COMPLEX_CHILD_TAGS:
            local = etree.QName(node).localname
            if local not in found:
                found.append(local)
    return found


def _build_run_with_text(text: str, rpr_template: etree._Element | None) -> etree._Element:
    run = etree.Element(_w("r"))
    if rpr_template is not None:
        run.append(copy.deepcopy(rpr_template))

    lines = text.split("\n")
    for line_idx, line in enumerate(lines):
        if line_idx > 0:
            run.append(etree.Element(_w("br")))
        segments = line.split("\t")
        for seg_idx, seg in enumerate(segments):
            if seg_idx > 0:
                run.append(etree.Element(_w("tab")))
            if seg or (len(lines) == 1 and len(segments) == 1):
                t_el = etree.Element(_w("t"))
                t_el.set(XML_SPACE, "preserve")
                t_el.text = seg
                run.append(t_el)
    return run


def validate_ooxml_package(docx_path: Path) -> tuple[bool, list[str]]:
    """Validate ZIP CRCs, required OOXML entries, well-formed XML, and internal relationships."""
    errors: list[str] = []
    if not docx_path.is_file():
        return False, [f"File not found: {docx_path}"]

    try:
        with zipfile.ZipFile(docx_path, "r") as zf:
            bad_crc = zf.testzip()
            if bad_crc is not None:
                errors.append(f"Corrupted ZIP CRC in member: {bad_crc}")

            names = set(zf.namelist())
            for req in ("[Content_Types].xml", "_rels/.rels", "word/document.xml"):
                if req not in names:
                    errors.append(f"Missing required OOXML entry: {req}")

            parser = etree.XMLParser(resolve_entities=False, no_network=True)
            for name in names:
                if name.endswith((".xml", ".rels")):
                    try:
                        etree.fromstring(zf.read(name), parser=parser)
                    except etree.XMLSyntaxError as exc:
                        errors.append(f"Malformed XML in {name}: {exc}")

            if "word/_rels/document.xml.rels" in names:
                try:
                    rels_root = etree.fromstring(zf.read("word/_rels/document.xml.rels"), parser=parser)
                    for rel in rels_root.findall(f"{{{REL_NS}}}Relationship"):
                        target_mode = (rel.get("TargetMode") or "").strip()
                        target = (rel.get("Target") or "").strip()
                        if target_mode.lower() == "external" or not target:
                            continue
                        resolved = (
                            target.lstrip("/")
                            if target.startswith("/")
                            else posixpath.normpath(posixpath.join("word", target))
                        )
                        if resolved not in names:
                            errors.append(f"Broken internal relationship target: {target} -> {resolved}")
                except etree.XMLSyntaxError as exc:
                    errors.append(f"Failed to parse document.xml.rels: {exc}")
    except zipfile.BadZipFile as exc:
        errors.append(f"Corrupted ZIP/DOCX archive: {exc}")

    return len(errors) == 0, errors


def apply_paragraph_patch(
    src_path: Path,
    patch_map: dict[str, str],
    dst_path: Path | None = None,
    allow_complex_nodes: bool = False,
) -> tuple[Path, int]:
    """Apply a paragraph text patch atomically while preserving styles, bookmarks, and media."""
    resolved_src = src_path.resolve()
    resolved_dst = (
        dst_path.resolve()
        if dst_path is not None
        else resolved_src.with_name(f"{resolved_src.stem}_edited{resolved_src.suffix}")
    )

    if resolved_dst == resolved_src:
        bak_path = resolved_src.with_name(f"{resolved_src.name}.bak")
        shutil.copy2(resolved_src, bak_path)

    with zipfile.ZipFile(resolved_src, "r") as zf_in:
        doc_bytes = zf_in.read("word/document.xml")

    parser = etree.XMLParser(remove_blank_text=False, resolve_entities=False, no_network=True)
    root = etree.fromstring(doc_bytes, parser=parser)
    p_elements = root.findall(f".//{_w('p')}")

    id_to_idx = {f"P_{i:04d}": i for i in range(len(p_elements))}
    missing_ids = [pid for pid in patch_map if pid not in id_to_idx]
    if missing_ids:
        raise KeyError(f"Paragraph IDs not found in DOCX: {missing_ids}")

    edited_count = 0
    for pid, new_text in patch_map.items():
        p_el = p_elements[id_to_idx[pid]]
        complex_found = _has_complex_nodes(p_el)
        if complex_found and not allow_complex_nodes:
            raise RuntimeError(
                f"Edit blocked on {pid}: contains complex nodes {complex_found}. "
                "Pass allow_complex_nodes=True to override."
            )

        ppr = p_el.find(_w("pPr"))
        first_run = p_el.find(_w("r"))
        rpr_template = first_run.find(_w("rPr")) if first_run is not None else None

        preserved_children: list[etree._Element] = []
        if ppr is not None:
            preserved_children.append(copy.deepcopy(ppr))

        markers_after: list[etree._Element] = []
        seen_run = False
        for child in list(p_el):
            if child.tag == _w("r"):
                seen_run = True
            elif child.tag in PRESERVE_MARKER_TAGS:
                if not seen_run:
                    preserved_children.append(copy.deepcopy(child))
                else:
                    markers_after.append(copy.deepcopy(child))

        for child in list(p_el):
            p_el.remove(child)

        for node in preserved_children:
            p_el.append(node)
        p_el.append(_build_run_with_text(new_text, rpr_template))
        for node in markers_after:
            p_el.append(node)
        edited_count += 1

    new_doc_bytes = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)

    resolved_dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".docx_xml_", suffix=".docx", dir=str(resolved_dst.parent))
    os.close(fd)
    tmp_path = Path(tmp_name)

    try:
        with zipfile.ZipFile(resolved_src, "r") as zf_in, zipfile.ZipFile(tmp_path, "w") as zf_out:
            for info in zf_in.infolist():
                out_info = zipfile.ZipInfo(filename=info.filename, date_time=info.date_time)
                out_info.compress_type = info.compress_type
                out_info.external_attr = info.external_attr
                if info.filename == "word/document.xml":
                    zf_out.writestr(out_info, new_doc_bytes)
                else:
                    zf_out.writestr(out_info, zf_in.read(info.filename))
        shutil.move(str(tmp_path), str(resolved_dst))
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)

    ok, errors = validate_ooxml_package(resolved_dst)
    if not ok:
        raise RuntimeError(f"OOXML validation failed after patch: {errors}")

    return resolved_dst, edited_count


def _cmd_summary(args: argparse.Namespace) -> int:
    paragraphs, sections, stats_info = index_paragraphs(Path(args.file))
    del paragraphs
    if args.json:
        print(json.dumps({"stats": stats_info, "sections": sections}, ensure_ascii=False, indent=2))
        return 0

    print(
        f"[DOCX Summary] {Path(args.file).name} | ZIP: {_format_bytes(stats_info['zip_bytes'])} | "
        f"document.xml: {_format_bytes(stats_info['document_xml_bytes'])} | "
        f"Media skipped: {_format_bytes(stats_info['media_bytes_skipped'])} "
        f"({stats_info['media_files_skipped']} files, {stats_info['media_pct_skipped']:.1f}%)"
    )
    print(
        f"Paragraphs: {stats_info['total_paragraphs']} | Tables: {stats_info['total_tables']} | "
        f"Words: {stats_info['total_words']}"
    )
    for idx, sec in enumerate(sections, start=1):
        short_title = (sec["section"][:46] + "...") if len(sec["section"]) > 49 else sec["section"]
        print(f"{idx:02d}. {short_title:<50} | {sec['start_id']}..{sec['end_id']} | {sec['words']} words")
    return 0


def _cmd_extract(args: argparse.Namespace) -> int:
    selected = extract_paragraphs(Path(args.file), section=args.section, range_spec=args.range)
    if args.format == "text":
        output_str = "\n".join(f"[{p['id']} | {p['style']}] {p['text']}" for p in selected)
    else:
        compact = [
            {"id": p["id"], "style": p["style"], "is_heading": p["is_heading"], "text": p["text"]}
            for p in selected
        ]
        output_str = json.dumps(compact, ensure_ascii=False, indent=2)

    if args.output:
        out_path = Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(output_str + "\n", encoding="utf-8", newline="\n")
        print(f"[DOCX Extract] {len(selected)} paragraphs written to {out_path}")
    else:
        print(output_str)
    return 0


def _cmd_apply(args: argparse.Namespace) -> int:
    patch_map = _load_patch_map(Path(args.patch).resolve())
    dst_arg = Path(args.output) if args.output else None
    dst_path, edited_count = apply_paragraph_patch(
        src_path=Path(args.file),
        patch_map=patch_map,
        dst_path=dst_arg,
        allow_complex_nodes=args.allow_complex_nodes,
    )
    print(f"[DOCX Apply OK] {edited_count} paragraph(s) edited | OOXML PASS -> {dst_path}")

    if not args.skip_audit:
        csv_dirs = [Path(p) for p in args.audit_csv_dir]
        if not csv_dirs:
            cand_local = dst_path.parent / "audit_outputs"
            if cand_local.is_dir():
                csv_dirs = [cand_local]
        audit_out_dir = (
            Path(args.audit_output_dir)
            if args.audit_output_dir
            else (dst_path.parent / "manuscript_audit_outputs")
        )
        report = audit_manuscript(
            manuscript_path=dst_path,
            csv_targets=csv_dirs,
            output_dir=audit_out_dir,
            offline=not args.audit_online,
        )
        c = report["counts"]
        print(
            f"[Post-Edit Audit] missing_refs={c['missing_refs']} | doi_404={c['doi_404']} | "
            f"retracted={c['retracted']} | orphan_numbers={c['orphan_numbers']}"
        )
        if args.fail_on_audit_alert and (
            c["missing_refs"] > 0 or c["doi_404"] > 0 or c["retracted"] > 0 or c["orphan_numbers"] > 0
        ):
            return 2
    return 0


def _cmd_validate(args: argparse.Namespace) -> int:
    ok, errors = validate_ooxml_package(Path(args.file))
    if ok:
        print(f"[DOCX Validate OK] ZIP/XML/Rels integrity passed: {args.file}")
        return 0
    for err in errors:
        print(f"[OOXML ERROR] {err}", file=sys.stderr)
    return 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="OOXML surgery and validation for large DOCX manuscripts.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_sum = sub.add_parser("summary", help="List sections, paragraph IDs, and skipped media stats.")
    p_sum.add_argument("file", help="Path to .docx file")
    p_sum.add_argument("--json", action="store_true", help="Emit JSON output")

    p_ext = sub.add_parser("extract", help="Extract paragraphs by section regex or index range.")
    p_ext.add_argument("file", help="Path to .docx file")
    p_ext.add_argument("--section", help="Section name or regex")
    p_ext.add_argument("--range", help="Paragraph index range (e.g., P_0010:P_0030)")
    p_ext.add_argument("--output", help="Write extracted output to file")
    p_ext.add_argument("--format", choices=["json", "text"], default="json")

    p_apl = sub.add_parser("apply", help="Apply a JSON paragraph patch while preserving XML and media.")
    p_apl.add_argument("file", help="Source .docx file")
    p_apl.add_argument("--patch", required=True, help="Path to patch.json")
    p_apl.add_argument("--output", help="Output .docx path")
    p_apl.add_argument(
        "--allow-complex-nodes", action="store_true", help="Allow overwriting drawings/footnotes"
    )
    p_apl.add_argument("--skip-audit", action="store_true", help="Skip post-edit citation/parity audit")
    p_apl.add_argument("--audit-online", action="store_true", help="Enable OpenAlex/CrossRef API checks")
    p_apl.add_argument("--audit-csv-dir", nargs="+", default=[], help="CSV paths for numeric parity checks")
    p_apl.add_argument("--audit-output-dir", default=None, help="Directory for post-edit audit CSVs")
    p_apl.add_argument(
        "--fail-on-audit-alert", action="store_true", help="Return exit code 2 on audit alerts"
    )

    p_val = sub.add_parser("validate", help="Validate ZIP CRCs, XML well-formedness, and relationships.")
    p_val.add_argument("file", help="Path to .docx file")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "summary":
        return _cmd_summary(args)
    if args.command == "extract":
        return _cmd_extract(args)
    if args.command == "apply":
        return _cmd_apply(args)
    if args.command == "validate":
        return _cmd_validate(args)
    return 1


if __name__ == "__main__":
    sys.exit(main())
