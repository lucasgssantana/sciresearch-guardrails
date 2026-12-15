"""Deterministic APA 7 citation, DOI, and numeric parity auditor (zero LLM tokens)."""

from __future__ import annotations

import argparse
import csv
import re
import sys
import unicodedata
import urllib.parse
import zipfile
from pathlib import Path
from typing import Any

import httpx
from lxml import etree
from lxml import html as lxml_html

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
W_TAG = f"{{{W_NS}}}"

OK_CITED_AND_REFERENCED = "OK_CITED_AND_REFERENCED"
CITATION_MISSING_REF = "CITATION_MISSING_REF"
UNUSED_REFERENCE = "UNUSED_REFERENCE"

VERIFIED_DOI = "VERIFIED_DOI"
VERIFIED_TITLE_OPENALEX = "VERIFIED_TITLE_OPENALEX"
YEAR_MISMATCH = "YEAR_MISMATCH"
RETRACTED_ARTICLE = "RETRACTED_ARTICLE"
INVALID_DOI_404 = "INVALID_DOI_404"
NETWORK_ERROR = "NETWORK_ERROR"
MANUAL_VERIFICATION_REQUIRED = "MANUAL_VERIFICATION_REQUIRED"
OFFLINE_SKIPPED = "OFFLINE_SKIPPED"

EXACT_PARITY = "EXACT_PARITY"
ROUNDING_PARITY = "ROUNDING_PARITY"
ORPHAN_NUMBER = "ORPHAN_NUMBER"
NO_CSV_PROVIDED = "NO_CSV_PROVIDED"

REF_HEADING_RE = re.compile(
    r"^\s*(?:#{1,6}\s*)?(?:references|bibliography|refer[êe]ncias(?:\s+bibliogr[áa]ficas)?|bibliografia)\s*:?\s*$",
    re.IGNORECASE,
)

DOI_RE = re.compile(r"10\.\d{4,9}/[-._;()/:A-Za-z0-9]+")
YEAR_PARENS_RE = re.compile(r"\(((?:19|20)\d{2}[a-z]?)\)", re.IGNORECASE)

PAREN_CIT_BLOCK_RE = re.compile(r"\(([^()]{3,220}?(?:19|20)\d{2}[a-z]?[^()]*)\)")
PAREN_ENTRY_RE = re.compile(
    r"^\s*(?:(?:e\.g\.|cf\.|see|ver|vide|for\s+example|por\s+exemplo)\s*,?\s*)?"
    r"([A-ZÀ-ÖØ-Þ][A-Za-zÀ-ÖØ-öø-ÿ'’-]+(?:\s+(?:da|de|do|dos|das|van|von|del|la|le)\s+[A-ZÀ-ÖØ-Þ][A-Za-zÀ-ÖØ-öø-ÿ'’-]+)*)"
    r"(?:\s+(?:et\s+al\.|&|and|e)\s+[^,;()]+)?"
    r",\s*((?:19|20)\d{2}[a-z]?)",
    re.IGNORECASE,
)

NARRATIVE_CIT_RE = re.compile(
    r"\b([A-ZÀ-ÖØ-Þ][A-Za-zÀ-ÖØ-öø-ÿ'’-]{1,40}"
    r"(?:\s+(?:et\s+al\.|(?:&|and|e)\s+[A-ZÀ-ÖØ-Þ][A-Za-zÀ-ÖØ-öø-ÿ'’-]{1,40}))?)"
    r"\s*\(((?:19|20)\d{2}[a-z]?)\)"
)

STOP_NARRATIVE_WORDS = {
    "table",
    "figure",
    "fig",
    "section",
    "chapter",
    "model",
    "study",
    "version",
    "year",
    "equation",
    "panel",
    "group",
    "tabela",
    "figura",
    "secao",
    "capitulo",
    "modelo",
    "estudo",
    "versao",
    "ano",
    "equacao",
    "painel",
    "grupo",
}

METRIC_VALUE_RE = re.compile(
    r"(?P<label>"
    r"ROC[\s-]*AUC|PR[\s-]*AUC|Balanced\s+Accuracy|Brier(?:\s+Score)?|AUC|ECE|MCC|"
    r"Cronbach(?:'s)?(?:\s+alpha|\s+alfa)?|McDonald(?:'s)?\s+omega|"
    r"RMSEA|SRMR|CFI|TLI|NNFI|GFI|AGFI|"
    r"(?<![A-Za-zÀ-ÿ])[αωprdMg](?![A-Za-zÀ-ÿ])|"
    r"(?<![A-Za-zÀ-ÿ])(?:SD|DP)(?![A-Za-zÀ-ÿ])"
    r")"
    r"\s*(?:[=<>≤≥:]|\bof\b|\bwas\b|\bequal\s+to\b|\bde\b|\bfoi\b)?\s*"
    r"(?P<num>[-−]?\d+(?:[.,]\d+)?)\s*(?P<pct>%)?",
    re.IGNORECASE,
)

CI95_RE = re.compile(
    r"(?:95%\s*CI|CI\s*95%|IC\s*95%)\s*[:=]?\s*"
    r"[\[\(]\s*(?P<a>[-−]?\d+(?:[.,]\d+)?)\s*(?:[,;]|to|a)\s*(?P<b>[-−]?\d+(?:[.,]\d+)?)\s*[\]\)]",
    re.IGNORECASE,
)


def _norm_text(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text or "")
    ascii_only = "".join(ch for ch in nfkd if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", ascii_only).strip().lower()


def _norm_surname(raw: str) -> str:
    cleaned = re.sub(r"[^A-Za-zÀ-ÖØ-öø-ÿ'’-]", " ", raw or "").strip()
    first = cleaned.split()[0] if cleaned else ""
    return _norm_text(first)


def _clean_doi(raw_doi: str) -> str:
    doi = raw_doi.strip()
    doi = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", doi, flags=re.IGNORECASE)
    doi = doi.rstrip(".,;:)]}>\"'")
    return doi.lower()


def read_manuscript_lines(path: Path) -> list[str]:
    """Read non-empty text lines from .docx, .html, .md, or .txt manuscripts."""
    if not path.is_file():
        raise FileNotFoundError(f"Manuscript not found: {path}")

    ext = path.suffix.lower()
    if ext == ".docx":
        with zipfile.ZipFile(path, "r") as zf:
            if "word/document.xml" not in zf.namelist():
                raise ValueError("Invalid DOCX: missing word/document.xml.")
            parser = etree.XMLParser(resolve_entities=False, no_network=True)
            root = etree.fromstring(zf.read("word/document.xml"), parser=parser)
        lines: list[str] = []
        for p_el in root.findall(f".//{W_TAG}p"):
            parts: list[str] = []
            for node in p_el.iter():
                if node.tag == f"{W_TAG}t" and node.text:
                    parts.append(node.text)
                elif node.tag == f"{W_TAG}tab":
                    parts.append("\t")
                elif node.tag in (f"{W_TAG}br", f"{W_TAG}cr"):
                    parts.append("\n")
            txt = "".join(parts).strip()
            if txt:
                lines.append(txt)
        return lines

    if ext in (".html", ".htm"):
        raw_html = path.read_text(encoding="utf-8", errors="replace")
        doc = lxml_html.fromstring(raw_html)
        for bad in doc.xpath("//script|//style|//noscript"):
            parent = bad.getparent()
            if parent is not None:
                parent.remove(bad)
        text_content = doc.text_content()
        return [ln.strip() for ln in text_content.splitlines() if ln.strip()]

    raw_txt = path.read_text(encoding="utf-8-sig", errors="replace")
    return [ln.strip() for ln in raw_txt.splitlines() if ln.strip()]


def split_body_and_references(lines: list[str]) -> tuple[list[str], list[str]]:
    """Split manuscript lines into body lines and trailing reference lines."""
    ref_idx: int | None = None
    for idx, line in enumerate(lines):
        plain = re.sub(r"[*_`#]", "", line).strip()
        if REF_HEADING_RE.match(plain):
            ref_idx = idx
    if ref_idx is None:
        return lines, []
    return lines[:ref_idx], lines[ref_idx + 1 :]


def extract_body_citations(body_lines: list[str]) -> list[dict[str, str]]:
    """Extract unique parenthetical and narrative APA 7 in-text citations."""
    citations: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()

    for line_no, line in enumerate(body_lines, start=1):
        for match in PAREN_CIT_BLOCK_RE.finditer(line):
            block = match.group(1)
            for seg in block.split(";"):
                em = PAREN_ENTRY_RE.match(seg)
                if not em:
                    continue
                surname = _norm_surname(em.group(1))
                year = em.group(2).lower()
                if not surname or surname in STOP_NARRATIVE_WORDS:
                    continue
                key = (surname, year)
                if key not in seen:
                    seen.add(key)
                    citations.append(
                        {
                            "author_norm": surname,
                            "year": year,
                            "key": f"{surname}_{year}",
                            "sample_text": seg.strip(),
                            "approx_line": str(line_no),
                            "kind": "parenthetical",
                        }
                    )

        for match in NARRATIVE_CIT_RE.finditer(line):
            author_chunk = match.group(1)
            first_word = re.split(r"\s+(?:et\s+al\.|&|and|e)\b", author_chunk, maxsplit=1)[0]
            surname = _norm_surname(first_word)
            year = match.group(2).lower()
            if not surname or surname in STOP_NARRATIVE_WORDS:
                continue
            key = (surname, year)
            if key not in seen:
                seen.add(key)
                citations.append(
                    {
                        "author_norm": surname,
                        "year": year,
                        "key": f"{surname}_{year}",
                        "sample_text": match.group(0).strip(),
                        "approx_line": str(line_no),
                        "kind": "narrative",
                    }
                )

    return citations


def parse_reference_entries(ref_lines: list[str]) -> list[dict[str, str]]:
    """Parse reference-list lines into normalized author-year keys and DOIs."""
    entries: list[dict[str, str]] = []
    for idx, raw_ln in enumerate(ref_lines, start=1):
        cleaned = re.sub(r"^\s*(?:[-*•]|\d+[.)])\s+", "", raw_ln).strip()
        if len(cleaned) < 12:
            continue
        if re.match(r"^(?:#{1,6}\s+|appendix|annex|ap[êe]ndice|anexo)", cleaned, re.IGNORECASE):
            break

        ym = YEAR_PARENS_RE.search(cleaned)
        year = ym.group(1).lower() if ym else ""

        prefix = cleaned[: ym.start()] if ym else cleaned.split(",", 1)[0]
        first_author_token = prefix.split(",", 1)[0].strip()
        surname = _norm_surname(first_author_token)

        doi_m = DOI_RE.search(cleaned)
        doi = _clean_doi(doi_m.group(0)) if doi_m else ""

        if ym:
            after_year = cleaned[ym.end() :].lstrip(" .:-")
            title_cut = re.split(r"\.\s+(?:[A-ZÀ-ÖØ-Þ]|https?://|doi:)|https?://", after_year, maxsplit=1)[0]
            title = title_cut.strip(" .")
        else:
            title = cleaned[:140]

        entries.append(
            {
                "ref_id": f"REF_{idx:03d}",
                "author_norm": surname,
                "year": year,
                "key": f"{surname}_{year}" if (surname and year) else f"ref_{idx:03d}",
                "doi": doi,
                "extracted_title": title[:220],
                "raw_text": cleaned[:300],
            }
        )
    return entries


def cross_reference_apa(
    body_citations: list[dict[str, str]],
    ref_entries: list[dict[str, str]],
) -> list[dict[str, str]]:
    """Cross-check in-text citations against reference list entries."""
    cit_keys = {c["key"]: c for c in body_citations}
    ref_keys = {r["key"]: r for r in ref_entries}
    rows: list[dict[str, str]] = []

    for key, cit in cit_keys.items():
        if key in ref_keys:
            rows.append(
                {
                    "key": key,
                    "status": OK_CITED_AND_REFERENCED,
                    "citation_sample": cit["sample_text"],
                    "ref_id": ref_keys[key]["ref_id"],
                    "doi": ref_keys[key]["doi"],
                }
            )
        else:
            rows.append(
                {
                    "key": key,
                    "status": CITATION_MISSING_REF,
                    "citation_sample": cit["sample_text"],
                    "ref_id": "",
                    "doi": "",
                }
            )

    for key, ref in ref_keys.items():
        if key not in cit_keys:
            rows.append(
                {
                    "key": key,
                    "status": UNUSED_REFERENCE,
                    "citation_sample": "",
                    "ref_id": ref["ref_id"],
                    "doi": ref["doi"],
                }
            )
    return rows


def _title_similarity(a: str, b: str) -> float:
    ta = set(re.findall(r"[a-z0-9]{3,}", _norm_text(a)))
    tb = set(re.findall(r"[a-z0-9]{3,}", _norm_text(b)))
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def crossref_is_retracted(msg: dict[str, Any]) -> bool:
    """Detect retraction metadata in CrossRef work JSON without flagging retraction notices."""
    relation = msg.get("relation") or {}
    if isinstance(relation, dict) and (relation.get("is-retracted-by") or relation.get("has-retraction")):
        return True
    updated_by = msg.get("updated-by") or []
    if isinstance(updated_by, list):
        for item in updated_by:
            if not isinstance(item, dict):
                continue
            desc = f"{item.get('type', '')} {item.get('label', '')}".lower()
            if "retract" in desc or "withdraw" in desc:
                return True
    return False


def verify_references_external(
    ref_entries: list[dict[str, str]],
    offline: bool,
    polite_email: str,
) -> list[dict[str, str]]:
    """Verify DOIs and metadata via OpenAlex and CrossRef without transmitting body text."""
    results: list[dict[str, str]] = []
    if not ref_entries:
        return results

    if offline:
        for ref in ref_entries:
            results.append(
                {
                    "ref_id": ref["ref_id"],
                    "author_year": ref["key"],
                    "reported_doi": ref["doi"],
                    "verification_status": OFFLINE_SKIPPED,
                    "api_source": "offline",
                    "api_title": "",
                    "api_year": "",
                    "api_doi": "",
                }
            )
        return results

    headers = {"User-Agent": f"SciResearchGuardrails/0.1 (mailto:{polite_email})"}
    openalex_by_doi: dict[str, dict[str, Any]] = {}
    unique_dois = sorted({r["doi"] for r in ref_entries if r["doi"]})

    with httpx.Client(timeout=12.0, follow_redirects=True, headers=headers) as client:
        for i in range(0, len(unique_dois), 40):
            batch = unique_dois[i : i + 40]
            filter_expr = "|".join(f"https://doi.org/{d}" for d in batch)
            url = (
                f"https://api.openalex.org/works?filter=doi:{urllib.parse.quote(filter_expr, safe=':|/')}"
                "&per-page=50&select=doi,title,publication_year,authorships,is_retracted"
            )
            try:
                resp = client.get(url)
                if resp.status_code == 200:
                    for item in resp.json().get("results", []):
                        raw_d = _clean_doi(str(item.get("doi") or ""))
                        if raw_d:
                            openalex_by_doi[raw_d] = item
            except httpx.HTTPError:
                continue

        for ref in ref_entries:
            doi = ref["doi"]
            year_digits = re.sub(r"[^0-9]", "", ref["year"])
            year_int = int(year_digits) if year_digits else None

            if doi:
                if doi in openalex_by_doi:
                    work = openalex_by_doi[doi]
                    api_year = work.get("publication_year")
                    api_title = str(work.get("title") or "")
                    if bool(work.get("is_retracted")):
                        status = RETRACTED_ARTICLE
                    elif year_int and api_year and abs(int(api_year) - year_int) > 1:
                        status = YEAR_MISMATCH
                    else:
                        status = VERIFIED_DOI
                    results.append(
                        {
                            "ref_id": ref["ref_id"],
                            "author_year": ref["key"],
                            "reported_doi": doi,
                            "verification_status": status,
                            "api_source": "OpenAlex",
                            "api_title": api_title[:200],
                            "api_year": str(api_year or ""),
                            "api_doi": doi,
                        }
                    )
                    continue

                cr_status = INVALID_DOI_404
                cr_title = ""
                cr_year = ""
                try:
                    cr_resp = client.get(
                        f"https://api.crossref.org/works/{urllib.parse.quote(doi, safe='/')}"
                    )
                    if cr_resp.status_code == 200:
                        msg = cr_resp.json().get("message", {})
                        titles = msg.get("title") or []
                        cr_title = str(titles[0]) if titles else ""
                        issued = (msg.get("issued") or {}).get("date-parts") or [[]]
                        if issued and issued[0]:
                            cr_year = str(issued[0][0])
                        if crossref_is_retracted(msg):
                            cr_status = RETRACTED_ARTICLE
                        elif year_int and cr_year.isdigit() and abs(int(cr_year) - year_int) > 1:
                            cr_status = YEAR_MISMATCH
                        else:
                            cr_status = VERIFIED_DOI
                except httpx.HTTPError:
                    cr_status = NETWORK_ERROR

                results.append(
                    {
                        "ref_id": ref["ref_id"],
                        "author_year": ref["key"],
                        "reported_doi": doi,
                        "verification_status": cr_status,
                        "api_source": "CrossRef" if cr_status != INVALID_DOI_404 else "OpenAlex+CrossRef",
                        "api_title": cr_title[:200],
                        "api_year": cr_year,
                        "api_doi": doi
                        if cr_status in (VERIFIED_DOI, YEAR_MISMATCH, RETRACTED_ARTICLE)
                        else "",
                    }
                )
            else:
                query_title = ref["extracted_title"] or ref["raw_text"][:100]
                matched_status = MANUAL_VERIFICATION_REQUIRED
                api_title = ""
                api_year = ""
                api_doi = ""
                try:
                    q = urllib.parse.quote(query_title)
                    s_resp = client.get(
                        f"https://api.openalex.org/works?search={q}&per-page=3&select=doi,title,publication_year,authorships,is_retracted"
                    )
                    if s_resp.status_code == 200:
                        for cand in s_resp.json().get("results", []):
                            c_title = str(cand.get("title") or "")
                            c_year = cand.get("publication_year")
                            sim = _title_similarity(query_title, c_title)
                            year_ok = (
                                (year_int is None) or (c_year is None) or (abs(int(c_year) - year_int) <= 1)
                            )
                            if sim >= 0.45 and year_ok:
                                matched_status = (
                                    RETRACTED_ARTICLE
                                    if bool(cand.get("is_retracted"))
                                    else VERIFIED_TITLE_OPENALEX
                                )
                                api_title = c_title[:200]
                                api_year = str(c_year or "")
                                api_doi = _clean_doi(str(cand.get("doi") or ""))
                                break
                except httpx.HTTPError:
                    matched_status = NETWORK_ERROR

                results.append(
                    {
                        "ref_id": ref["ref_id"],
                        "author_year": ref["key"],
                        "reported_doi": "",
                        "verification_status": matched_status,
                        "api_source": "OpenAlex_Search",
                        "api_title": api_title,
                        "api_year": api_year,
                        "api_doi": api_doi,
                    }
                )

    return results


def index_csv_numbers(csv_targets: list[Path]) -> list[tuple[float, str]]:
    """Index numeric cells across CSV files or directories for parity checking."""
    csv_files: list[Path] = []
    for target in csv_targets:
        if target.is_file() and target.suffix.lower() == ".csv":
            csv_files.append(target)
        elif target.is_dir():
            csv_files.extend(sorted(target.rglob("*.csv")))

    index: list[tuple[float, str]] = []
    for csv_path in csv_files:
        try:
            with csv_path.open("r", encoding="utf-8-sig", errors="replace", newline="") as f:
                reader = csv.DictReader(f)
                for row_idx, row in enumerate(reader, start=2):
                    for col, raw_val in row.items():
                        if raw_val is None:
                            continue
                        s = str(raw_val).strip().replace(",", ".")
                        if not s or s.lower() in {"nan", "na", "inf", "-inf"}:
                            continue
                        try:
                            val = float(s)
                            index.append((val, f"{csv_path.name}:{col}:L{row_idx}"))
                        except ValueError:
                            continue
        except OSError:
            continue
    return index


def _parse_reported_num(raw_num: str) -> tuple[float, int]:
    norm = raw_num.replace("−", "-").replace(",", ".").strip()
    val = float(norm)
    decimals = len(norm.split(".", 1)[1]) if "." in norm else 0
    return val, decimals


def _match_against_csv(
    val: float,
    decimals: int,
    is_pct: bool,
    csv_index: list[tuple[float, str]],
) -> tuple[str, str, str]:
    if not csv_index:
        return NO_CSV_PROVIDED, "", ""

    tol_round = 0.5 * (10.0 ** (-decimals)) + 1e-9
    candidates = [val]
    if is_pct:
        candidates.append(val / 100.0)

    best_exact: tuple[float, str] | None = None
    best_round: tuple[float, float, str] | None = None

    for cand in candidates:
        tol_cand = tol_round / 100.0 if (is_pct and cand != val) else tol_round
        for csv_val, origin in csv_index:
            diff = abs(cand - csv_val)
            if diff <= 1e-9:
                best_exact = (csv_val, origin)
                break
            if diff <= tol_cand and (best_round is None or diff < best_round[0]):
                best_round = (diff, csv_val, origin)
        if best_exact is not None:
            break

    if best_exact is not None:
        return EXACT_PARITY, f"{best_exact[0]}", best_exact[1]
    if best_round is not None:
        return ROUNDING_PARITY, f"{best_round[1]}", best_round[2]
    return ORPHAN_NUMBER, "", ""


def audit_body_numbers(body_lines: list[str], csv_index: list[tuple[float, str]]) -> list[dict[str, str]]:
    """Audit reported statistical metrics and 95% CIs against indexed CSV outputs."""
    findings: list[dict[str, str]] = []
    seen_occurrences: set[tuple[int, str, str]] = set()

    for line_no, line in enumerate(body_lines, start=1):
        for match in CI95_RE.finditer(line):
            for bound_name, raw_b in [("CI95_low", match.group("a")), ("CI95_high", match.group("b"))]:
                try:
                    val, dec = _parse_reported_num(raw_b)
                except ValueError:
                    continue
                occ_key = (line_no, bound_name, raw_b)
                if occ_key in seen_occurrences:
                    continue
                seen_occurrences.add(occ_key)
                status, csv_match, origin = _match_against_csv(val, dec, False, csv_index)
                findings.append(
                    {
                        "line": str(line_no),
                        "metric": bound_name,
                        "reported_value": raw_b,
                        "parity_status": status,
                        "csv_value": csv_match,
                        "csv_origin": origin,
                    }
                )

        for match in METRIC_VALUE_RE.finditer(line):
            label = re.sub(r"\s+", " ", match.group("label")).strip()
            raw_num = match.group("num")
            is_pct = bool(match.group("pct"))
            try:
                val, dec = _parse_reported_num(raw_num)
            except ValueError:
                continue
            occ_key = (line_no, label.lower(), raw_num)
            if occ_key in seen_occurrences:
                continue
            seen_occurrences.add(occ_key)
            status, csv_match, origin = _match_against_csv(val, dec, is_pct, csv_index)
            findings.append(
                {
                    "line": str(line_no),
                    "metric": label,
                    "reported_value": raw_num + ("%" if is_pct else ""),
                    "parity_status": status,
                    "csv_value": csv_match,
                    "csv_origin": origin,
                }
            )

    return findings


def _write_csv(path: Path, fieldnames: list[str], rows: list[dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def audit_manuscript(
    manuscript_path: Path,
    csv_targets: list[Path] | None = None,
    output_dir: Path | None = None,
    offline: bool = False,
    polite_email: str = "research-audit@example.org",
) -> dict[str, Any]:
    """Run full citation, DOI, and numeric parity audit and write CSV reports if output_dir is set."""
    lines = read_manuscript_lines(manuscript_path)
    body_lines, ref_lines = split_body_and_references(lines)

    body_citations = extract_body_citations(body_lines)
    ref_entries = parse_reference_entries(ref_lines)
    cross_rows = cross_reference_apa(body_citations, ref_entries)
    doi_rows = verify_references_external(ref_entries, offline=offline, polite_email=polite_email)

    csv_index = index_csv_numbers(csv_targets) if csv_targets else []
    num_rows = audit_body_numbers(body_lines, csv_index) if csv_index else []

    if output_dir is not None:
        _write_csv(
            output_dir / "audit_citations_dois.csv",
            [
                "ref_id",
                "author_year",
                "reported_doi",
                "verification_status",
                "api_source",
                "api_title",
                "api_year",
                "api_doi",
            ],
            doi_rows,
        )
        _write_csv(
            output_dir / "audit_cross_reference.csv",
            ["key", "status", "citation_sample", "ref_id", "doi"],
            cross_rows,
        )
        _write_csv(
            output_dir / "audit_numeric_parity.csv",
            ["line", "metric", "reported_value", "parity_status", "csv_value", "csv_origin"],
            num_rows,
        )

    missing_refs = [r for r in cross_rows if r["status"] == CITATION_MISSING_REF]
    unused_refs = [r for r in cross_rows if r["status"] == UNUSED_REFERENCE]
    doi_404 = [r for r in doi_rows if r["verification_status"] == INVALID_DOI_404]
    retracted = [r for r in doi_rows if r["verification_status"] == RETRACTED_ARTICLE]
    orphan_nums = [r for r in num_rows if r["parity_status"] == ORPHAN_NUMBER]

    return {
        "cross_rows": cross_rows,
        "doi_rows": doi_rows,
        "num_rows": num_rows,
        "counts": {
            "body_citations": len(body_citations),
            "references": len(ref_entries),
            "missing_refs": len(missing_refs),
            "unused_refs": len(unused_refs),
            "doi_404": len(doi_404),
            "retracted": len(retracted),
            "orphan_numbers": len(orphan_nums),
        },
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Deterministic APA 7 citation, DOI (OpenAlex/CrossRef), and CSV numeric parity auditor."
    )
    parser.add_argument("manuscript", help="Path to .docx, .md, .txt, or .html manuscript")
    parser.add_argument(
        "--csv-dir",
        nargs="+",
        default=[],
        help="CSV file(s) or directory(ies) containing empirical results",
    )
    parser.add_argument(
        "--output-dir", default="manuscript_audit_outputs", help="Output directory for CSV reports"
    )
    parser.add_argument("--offline", action="store_true", help="Skip external OpenAlex/CrossRef API calls")
    parser.add_argument(
        "--polite-email",
        default="research-audit@example.org",
        help="Contact email for OpenAlex/CrossRef User-Agent header",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    ms_path = Path(args.manuscript)
    out_dir = Path(args.output_dir)
    csv_targets = [Path(p) for p in args.csv_dir] if args.csv_dir else []

    report = audit_manuscript(
        manuscript_path=ms_path,
        csv_targets=csv_targets,
        output_dir=out_dir,
        offline=args.offline,
        polite_email=args.polite_email,
    )
    counts = report["counts"]
    print(
        f"[Audit OK] citations={counts['body_citations']} | references={counts['references']} | "
        f"missing_refs={counts['missing_refs']} | unused_refs={counts['unused_refs']} | "
        f"doi_404={counts['doi_404']} | retracted={counts['retracted']} | "
        f"orphan_numbers={counts['orphan_numbers']} -> {out_dir}"
    )
    has_blocking_issue = (
        counts["missing_refs"] > 0
        or counts["doi_404"] > 0
        or counts["retracted"] > 0
        or counts["orphan_numbers"] > 0
    )
    return 2 if has_blocking_issue else 0


if __name__ == "__main__":
    sys.exit(main())
