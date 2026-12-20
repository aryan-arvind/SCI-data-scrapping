"""Live fetcher for https://www.sci.gov.in/cause-list/ and official SCI PDFs."""

from __future__ import annotations

from datetime import datetime, timezone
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


async def fetch_pdf_bytes(pdf_url: str) -> bytes:
    """Download a verified SCI PDF into bytes."""
    clean_url = validate_sci_pdf_url(pdf_url)
    async with httpx.AsyncClient(headers=HEADERS, timeout=45.0, follow_redirects=True) as client:
        resp = await client.get(clean_url)
        resp.raise_for_status()
        return resp.content
