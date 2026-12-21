"""Live fetcher for https://www.sci.gov.in/cause-list/ and official SCI PDFs."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
from urllib.parse import urlparse

import httpx
from bs4 import BeautifulSoup

from models import CauseListFeed, CauseListLink

SCI_CAUSE_LIST_URL = "https://www.sci.gov.in/cause-list/"

ALLOWED_PDF_HOSTS = {
    "api.sci.gov.in",
    "webapi.sci.gov.in",
    "www.sci.gov.in",
    "sci.gov.in",
    "cdn.s3waas.gov.in",
}

# Exact 14 data columns in table.causelist-glance after Col 0 (COURT NUMBER)
GLANCE_COLUMNS: list[tuple[str, str, str]] = [
    ("JUDGE", "MISCELLANEOUS", "ADVANCE"),
    ("JUDGE", "MISCELLANEOUS", "MAIN"),
    ("JUDGE", "MISCELLANEOUS", "SUPPL."),
    ("JUDGE", "REGULAR", "MAIN"),
    ("JUDGE", "REGULAR", "SUPPL."),
    ("CHAMBER", "GENERAL", "MAIN"),
    ("CHAMBER", "GENERAL", "SUPPL."),
    ("SINGLE JUDGE", "GENERAL", "MAIN"),
    ("SINGLE JUDGE", "GENERAL", "SUPPL."),
    ("REVIEW & CURATIVE", "GENERAL", "MAIN"),
    ("REVIEW & CURATIVE", "GENERAL", "SUPPL."),
    ("REGISTRAR", "GENERAL", "MAIN"),
    ("REGISTRAR", "GENERAL", "SUPPL."),
    ("WEEKLY", "GENERAL", "MAIN"),
]

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    )
}


def validate_sci_pdf_url(pdf_url: str) -> str:
    """Allow only HTTPS URLs from official Supreme Court / S3WaaS hosts."""
    parsed = urlparse(pdf_url.strip())
    if parsed.scheme != "https" or parsed.hostname not in ALLOWED_PDF_HOSTS:
        raise ValueError(f"Unsupported or untrusted PDF host: {pdf_url}")
    if not parsed.path.lower().endswith(".pdf"):
        raise ValueError(f"URL does not point to a PDF: {pdf_url}")
    return pdf_url.strip()


def parse_glance_html(html: str, source_url: str = SCI_CAUSE_LIST_URL) -> CauseListFeed:
    """Parse the live 'Cause Lists at a Glance' table from sci.gov.in/cause-list/."""
    soup = BeautifulSoup(html, "html.parser")
    table = soup.select_one("table.causelist-glance")
    links: list[CauseListLink] = []

    if table is not None:
        tbody = table.find("tbody") or table
        active_court = "ALL COURTS"
        court_rows_remaining = 0

        for tr in tbody.find_all("tr"):
            cells = tr.find_all(["td", "th"])
            if not cells:
                continue

            col_offset = 0
            # Row with rowspan on col 0 carries COURT NUMBER; subsequent rows omit col 0
            if court_rows_remaining == 0 and len(cells) >= 15:
                active_court = " ".join(cells[0].get_text(strip=True).split()) or "ALL COURTS"
                rowspan = int(cells[0].get("rowspan") or 1)
                court_rows_remaining = max(0, rowspan - 1)
                col_offset = 1
            elif court_rows_remaining > 0:
                court_rows_remaining -= 1

            data_cells = cells[col_offset:]
            for idx, td in enumerate(data_cells):
                if idx >= len(GLANCE_COLUMNS):
                    break
                anchor = td.find("a", href=True)
                if anchor is None:
                    continue
                href = anchor["href"].strip()
                date_label = " ".join(anchor.get_text(strip=True).split())
                bench_cat, sub_cat, list_kind = GLANCE_COLUMNS[idx]
                links.append(
                    CauseListLink(
                        court_number=active_court,
                        bench_category=bench_cat,
                        sub_category=sub_cat,
                        list_kind=list_kind,
                        date_label=date_label,
                        pdf_url=href,
                    )
                )

    return CauseListFeed(
        source_url=source_url,
        fetched_at=datetime.now(timezone.utc).isoformat(),
        total_links=len(links),
        links=links,
    )


async def fetch_live_cause_list_feed() -> CauseListFeed:
    """Fetch live HTML from sci.gov.in/cause-list/ and extract all available PDF links."""
    async with httpx.AsyncClient(headers=HEADERS, timeout=25.0, follow_redirects=True) as client:
        resp = await client.get(SCI_CAUSE_LIST_URL)
        resp.raise_for_status()
    return parse_glance_html(resp.text, source_url=SCI_CAUSE_LIST_URL)


@dataclass
class PdfFetchResult:
    """Result of a conditional or full PDF download from SCI."""

    content: bytes | None
    not_modified: bool
    etag: str | None = None
    last_modified: str | None = None
    sha256: str | None = None


async def fetch_pdf_conditional(
    pdf_url: str,
    *,
    etag: str | None = None,
    last_modified: str | None = None,
) -> PdfFetchResult:
    """Download a verified SCI PDF using conditional headers when available."""
    clean_url = validate_sci_pdf_url(pdf_url)
    req_headers = dict(HEADERS)
    if etag:
        req_headers["If-None-Match"] = etag
    if last_modified:
        req_headers["If-Modified-Since"] = last_modified

    async with httpx.AsyncClient(headers=req_headers, timeout=45.0, follow_redirects=True) as client:
        resp = await client.get(clean_url)
        if resp.status_code == 304:
            return PdfFetchResult(
                content=None,
                not_modified=True,
                etag=resp.headers.get("ETag") or etag,
                last_modified=resp.headers.get("Last-Modified") or last_modified,
            )
        resp.raise_for_status()
        content = resp.content
        return PdfFetchResult(
            content=content,
            not_modified=False,
            etag=resp.headers.get("ETag"),
            last_modified=resp.headers.get("Last-Modified"),
            sha256=hashlib.sha256(content).hexdigest(),
        )


async def fetch_pdf_bytes(pdf_url: str) -> bytes:
    """Download a verified SCI PDF into bytes."""
    result = await fetch_pdf_conditional(pdf_url)
    assert result.content is not None
    return result.content
