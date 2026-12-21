"""Spatial & sequential parser for Supreme Court of India Cause List PDFs."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

import pymupdf as fitz

from models import CaseItem, ExtractedCauseList

SNO_RE = re.compile(r"^\d+(?:\.\d*)?$")
SNO_PREFIX_RE = re.compile(r"^(\d+(?:\.\d*)?)(?:\s+(.+))?$")
SNO_DOT_CONT_RE = re.compile(r"^(\.\d+)(?:\s+(.+))?$")
IA_START_RE = re.compile(r"^IA\s+No\.?\s*\d+", re.IGNORECASE)
SECTION_CODE_RE = re.compile(r"^(?:[IVX]+(?:-[A-Z0-9]+)?|PIL-W|PIL)$")
FOOTER_RE = re.compile(
    r"^(?:NEW DELHI|ADDITIONAL REGISTRAR|DEPUTY REGISTRAR|ASSISTANT REGISTRAR|\d{2}-\d{2}-\d{4}\s+\d{2}:\d{2}:\d{2}|Page\s*\d+|This is a computer)",
    re.IGNORECASE,
)

DEFAULT_THRESHOLDS = (64.0, 178.0, 418.0)  # (sno_max_x, case_max_x, party_max_x)


@dataclass
class _Line:
    text: str
    x0: float
    y0: float
    x1: float
    page: int


@dataclass
class _ItemBuilder:
    sequence: int
    sno: str
    page: int
    court_header: str | None = None
    stage: str | None = None
    is_connected: bool = False
    parent_sno: str | None = None
    case_lines: list[str] = field(default_factory=list)
    party_lines: list[tuple[int, float, str]] = field(default_factory=list)  # (page, y0, text)
    adv_lines: list[tuple[int, float, str]] = field(default_factory=list)


def _extract_page_lines(page: fitz.Page, page_num: int) -> list[_Line]:
    d = page.get_text("dict")
    out: list[_Line] = []
    for block in d.get("blocks", []):
        if block.get("type") != 0:
            continue
        for ln in block.get("lines", []):
            txt = " ".join("".join(s.get("text", "") for s in ln.get("spans", [])).split())
            if not txt:
                continue
            x0, y0, x1, _ = ln.get("bbox", (0.0, 0.0, 0.0, 0.0))
            out.append(_Line(text=txt, x0=float(x0), y0=float(y0), x1=float(x1), page=page_num))
    out.sort(key=lambda item: (round(item.y0, 1), round(item.x0, 1)))
    return out


def _detect_column_thresholds(lines: list[_Line]) -> tuple[float, float, float, float | None]:
    """Locate the table header row and compute dynamic (sno_max, case_max, party_max, header_y)."""
    header_y: float | None = None
    sno_x: float | None = None
    case_x: float | None = None
    party_x: float | None = None
    adv_x: float | None = None

    for ln in lines:
        low = ln.text.lower()
        if "sno." in low and "case no" in low:
            header_y = ln.y0
            sno_x = ln.x0
        elif low == "sno.":
            header_y = ln.y0
            sno_x = ln.x0
        elif "case no" in low and ln.x0 < 160:
            case_x = ln.x0
        elif "petitioner / respondent" in low:
            party_x = ln.x0
            if header_y is None:
                header_y = ln.y0
        elif "advocate" in low and ln.x0 > 350:
            adv_x = ln.x0

    if header_y is None:
        return (*DEFAULT_THRESHOLDS, None)

    sno_max = (case_x - 4.0) if case_x is not None else ((sno_x + 22.0) if sno_x is not None else DEFAULT_THRESHOLDS[0])
    case_max = (party_x - 4.0) if party_x is not None else DEFAULT_THRESHOLDS[1]
    party_max = (adv_x - 6.0) if adv_x is not None else DEFAULT_THRESHOLDS[2]
    return sno_max, case_max, party_max, header_y


def _join_wrapped_lines(parts: list[str]) -> str:
    """Join PDF wrapped lines cleanly, preserving hyphenation vs normal word spacing."""
    out = ""
    for part in parts:
        chunk = part.strip()
        if not chunk:
            continue
        if not out:
            out = chunk
        elif out.endswith("-") and not out.endswith(" -"):
            # e.g. "PETITIONER-IN-" + "PERSON" -> "PETITIONER-IN-PERSON"
            out += chunk
        else:
            out += " " + chunk
    return out


def _looks_like_remark_line(text: str) -> bool:
    if IA_START_RE.match(text):
        return True
    upper = text.upper()
    if upper in {
        "FOR ADMISSION",
        "MEDIATION REPORT RECEIVED",
        "AFTER NOTICE",
        "FOR ORDERS",
        "FOR DISPOSAL",
        "FOR HEARING",
    }:
        return True
    if upper.startswith(("FOR ", "IA ", "[FRESH", "[AFTER NOTICE", "[ORDERS")):
        return True
    return False


def _split_advocate_entries(raw_lines: list[str]) -> list[str]:
    """Group wrapped advocate lines into clean individual advocate entries."""
    if not raw_lines:
        return []
    joined = _join_wrapped_lines(raw_lines)
    # Split cleanly when an AOR code + optional role tag ends before the next advocate
    # e.g. "PRAGYA BAGHEL- 1841" or "SHREEKANT NEELAPPA TERDAL- 909[R-1], RITUPARN UNIYAL- 4135 [R-2]"
    parts = [p.strip(" ,") for p in re.split(r",\s*(?=[A-Z])", joined) if p.strip(" ,")]
    return parts if parts else [joined]


def _finalize_item(builder: _ItemBuilder) -> CaseItem:
    # 1. Case number & section code
    case_parts = [c.strip() for c in builder.case_lines if c.strip()]
    section_code: str | None = None
    if len(case_parts) >= 2 and SECTION_CODE_RE.match(case_parts[-1]):
        section_code = case_parts.pop()
    case_number = _join_wrapped_lines(case_parts)

    # 2. Split Column 3 into Petitioner, Respondent, Remarks, and IAs around "Versus"
    versus_pos: tuple[int, float] | None = None
    pet_lines: list[str] = []
    resp_lines: list[str] = []
    remark_lines: list[str] = []
    ia_list: list[str] = []
    in_remarks = False

    for pg, y0, txt in builder.party_lines:
        if txt.strip().lower() == "versus" and versus_pos is None:
            versus_pos = (pg, y0)
            continue

        if versus_pos is None:
            if _looks_like_remark_line(txt) and not pet_lines:
                remark_lines.append(txt)
            else:
                pet_lines.append(txt)
        else:
            if IA_START_RE.match(txt):
                in_remarks = True
                ia_list.append(txt)
            elif in_remarks:
                if ia_list:
                    ia_list[-1] = _join_wrapped_lines([ia_list[-1], txt])
                else:
                    remark_lines.append(txt)
            elif _looks_like_remark_line(txt):
                in_remarks = True
                remark_lines.append(txt)
            else:
                resp_lines.append(txt)

    # 3. Split Advocates into Petitioner vs Respondent around Versus position
    pet_adv_raw: list[str] = []
    resp_adv_raw: list[str] = []
    for pg, y0, txt in builder.adv_lines:
        if versus_pos is None or (pg, y0) < versus_pos:
            pet_adv_raw.append(txt)
        else:
            resp_adv_raw.append(txt)

    return CaseItem(
        sequence=builder.sequence,
        sno=builder.sno,
        is_connected=builder.is_connected,
        parent_sno=builder.parent_sno,
        page=builder.page,
        court_header=builder.court_header,
        stage=builder.stage,
        case_number=case_number,
        section_code=section_code,
        petitioner=_join_wrapped_lines(pet_lines),
        respondent=_join_wrapped_lines(resp_lines),
        petitioner_advocates=_split_advocate_entries(pet_adv_raw),
        respondent_advocates=_split_advocate_entries(resp_adv_raw),
        remarks=remark_lines,
        interlocutory_applications=ia_list,
    )


def parse_cause_list_pdf(
    pdf_bytes: bytes,
    pdf_url: str,
    max_pages: int | None = None,
) -> ExtractedCauseList:
    """Parse an SCI Cause List PDF into structured, sequentially ordered matters."""
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    try:
        total_pages = len(doc)
        limit = min(total_pages, max_pages) if max_pages is not None and max_pages > 0 else total_pages

        title: str | None = None
        subtitle: str | None = None
        list_reference: str | None = None
        notice: str | None = None

        sno_max, case_max, party_max = DEFAULT_THRESHOLDS
        active_court_lines: list[str] = []
        active_stage: str | None = None
        items: list[_ItemBuilder] = []
        current: _ItemBuilder | None = None
        pending_sno_line: tuple[int, float] | None = None
        seq = 0

        for page_idx in range(limit):
            page_num = page_idx + 1
            lines = _extract_page_lines(doc[page_idx], page_num)
            if not lines:
                continue

            det_sno, det_case, det_party, header_y = _detect_column_thresholds(lines)
            if header_y is not None:
                sno_max, case_max, party_max = det_sno, det_case, det_party

            if page_num == 1:
                top_cutoff = header_y if header_y is not None else 175.0
                meta_lines = [
                    ln.text for ln in lines
                    if ln.y0 < (top_cutoff - 2.0) and not FOOTER_RE.match(ln.text)
                ]
                for ml in meta_lines:
                    up = ml.upper()
                    if "SUPREME COURT OF INDIA" in up and title is None:
                        title = ml
                    elif ("MATTERS TO BE LISTED" in up or "CAUSE LIST FOR DATED" in up) and subtitle is None:
                        subtitle = ml
                    elif ("ADVANCE LIST" in up or "MAIN LIST" in up or "SUPPLEMENTARY" in up) and list_reference is None:
                        list_reference = ml
                    elif "TENTATIVE LIST" in up and notice is None:
                        notice = ml
                    elif any(k in up for k in ("COURT", "HON'BLE", "TIME :")):
                        active_court_lines.append(ml)

            # Skip repeated header block on page 1 above table headers
            start_y = (header_y + 12.0) if (page_num == 1 and header_y is not None) else 0.0

            for ln in lines:
                if ln.y0 < start_y:
                    continue
                if FOOTER_RE.match(ln.text):
                    continue
                # Skip repeated table column headers on any page
                low = ln.text.lower()
                if (
                    ("sno." in low and "case no" in low)
                    or low in {"sno.", "case no.", "petitioner / respondent", "petitioner/respondent", "advocate"}
                ):
                    continue

                # Stage / Part / Court banner lines spanning left-to-center
                if ln.x0 < case_max and (
                    ln.text.startswith("[")
                    or ln.text.upper().startswith(("PART-", "COURT NO", "HON'BLE", "CHIEF JUSTICE"))
                ):
                    if ln.text.startswith("[") or ln.text.upper().startswith("PART-"):
                        active_stage = ln.text
                    else:
                        active_court_lines = [ln.text]
                    continue

                # Column 1: Serial No. -> starts a new matter in sequence
                # Handles:
                #   - standalone SNo ("1", "71.1", "156.")
                #   - wrapped continuations ("156." + "7", "71.1" + "0" -> "71.10", "1604" + ".1" -> "1604.1")
                #   - combined SNo + Case/Connected line ("71.5 Connected", "1046 C.A. No. 13157/2025")
                if ln.x0 < sno_max:
                    raw_sno_line = ln.text.strip()
                    dot_cont = SNO_DOT_CONT_RE.match(raw_sno_line)
                    if (
                        dot_cont
                        and current is not None
                        and pending_sno_line is not None
                        and pending_sno_line[0] == page_num
                        and 0 < (ln.y0 - pending_sno_line[1]) <= 16.0
                    ):
                        current.sno = current.sno + dot_cont.group(1)
                        current.is_connected = True
                        current.parent_sno = current.sno.split(".")[0]
                        pending_sno_line = None
                        rem = (dot_cont.group(2) or "").strip()
                        if rem:
                            if rem.lower() == "connected":
                                current.is_connected = True
                            else:
                                current.case_lines.append(rem)
                        continue

                    sno_match = SNO_PREFIX_RE.match(raw_sno_line)
                    if sno_match:
                        sno_val = sno_match.group(1)
                        rem = (sno_match.group(2) or "").strip()

                        if (
                            not rem
                            and current is not None
                            and pending_sno_line is not None
                            and pending_sno_line[0] == page_num
                            and 0 < (ln.y0 - pending_sno_line[1]) <= 16.0
                            and sno_val.isdigit()
                            and "." in current.sno
                        ):
                            current.sno = current.sno + sno_val
                            current.is_connected = True
                            current.parent_sno = current.sno.split(".")[0]
                            pending_sno_line = None
                            continue

                        if current is not None:
                            items.append(current)
                        seq += 1
                        is_conn = "." in sno_val
                        parent = sno_val.split(".")[0] if is_conn else None
                        current = _ItemBuilder(
                            sequence=seq,
                            sno=sno_val,
                            page=page_num,
                            court_header=" | ".join(active_court_lines) if active_court_lines else None,
                            stage=active_stage,
                            is_connected=is_conn,
                            parent_sno=parent,
                        )
                        pending_sno_line = (page_num, ln.y0) if not rem else None
                        if rem:
                            if rem.lower() == "connected":
                                current.is_connected = True
                            elif rem.lower().startswith("connected "):
                                current.is_connected = True
                                rest_case = rem[10:].strip()
                                if rest_case:
                                    current.case_lines.append(rest_case)
                            else:
                                current.case_lines.append(rem)
                        continue

                if current is None:
                    continue

                # "Connected" label can appear in Column 1 or at start of Column 2
                if ln.x0 < case_max and ln.text.strip().lower() == "connected":
                    current.is_connected = True
                    if current.parent_sno is None and "." in current.sno:
                        current.parent_sno = current.sno.split(".")[0]
                    continue

                # Column 2: Case No. & Section code
                if ln.x0 < case_max:
                    current.case_lines.append(ln.text)
                # Column 3: Petitioner / Versus / Respondent / Remarks / IAs
                elif ln.x0 < party_max:
                    current.party_lines.append((page_num, ln.y0, ln.text))
                # Column 4: Advocates
                else:
                    current.adv_lines.append((page_num, ln.y0, ln.text))

        if current is not None:
            items.append(current)

        finalized = [_finalize_item(b) for b in items]
        return ExtractedCauseList(
            pdf_url=pdf_url,
            title=title,
            subtitle=subtitle,
            list_reference=list_reference,
            notice=notice,
            total_pages=total_pages,
            pages_parsed=limit,
            total_items=len(finalized),
            items=finalized,
        )
    finally:
        doc.close()
