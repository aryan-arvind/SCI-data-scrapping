"""FastAPI application for live SCI Cause List fetching, structured PDF parsing, and UI."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

from models import CauseListFeed, ExtractedCauseList
from parser import parse_cause_list_pdf
from scraper import fetch_live_cause_list_feed, fetch_pdf_bytes, validate_sci_pdf_url

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

app = FastAPI(title="SCI Live Cause List Extractor", version="0.1.0")
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

# Simple bounded in-memory cache so the UI's PDF iframe + JSON extractor share one download
_PDF_CACHE: dict[str, bytes] = {}
MAX_CACHED_PDFS = 10


async def _get_pdf_cached(pdf_url: str) -> tuple[str, bytes]:
    try:
        clean_url = validate_sci_pdf_url(pdf_url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if clean_url in _PDF_CACHE:
        return clean_url, _PDF_CACHE[clean_url]

    try:
        pdf_bytes = await fetch_pdf_bytes(clean_url)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Failed to fetch PDF from SCI: {exc}") from exc

    if len(_PDF_CACHE) >= MAX_CACHED_PDFS:
        oldest_key = next(iter(_PDF_CACHE))
        del _PDF_CACHE[oldest_key]
    _PDF_CACHE[clean_url] = pdf_bytes
    return clean_url, pdf_bytes


@app.get("/", include_in_schema=False)
async def home() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/cause-lists", response_model=CauseListFeed)
async def get_live_cause_lists(
    refresh: bool = Query(False, description="Clear cached PDFs when refreshing live index"),
) -> CauseListFeed:
    """Fetch live available Cause List PDFs from https://www.sci.gov.in/cause-list/."""
    if refresh:
        _PDF_CACHE.clear()
    try:
        return await fetch_live_cause_list_feed()
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Could not fetch live data from sci.gov.in/cause-list/: {exc}",
        ) from exc


@app.get("/api/extract", response_model=ExtractedCauseList)
async def extract_cause_list(
    pdf_url: str = Query(..., description="Official SCI PDF URL to extract"),
    max_pages: int | None = Query(None, ge=1, description="Optional page limit for quick preview"),
) -> ExtractedCauseList:
    """Download (or read cached) SCI Cause List PDF and extract structured sequential matters."""
    clean_url, pdf_bytes = await _get_pdf_cached(pdf_url)
    try:
        return parse_cause_list_pdf(pdf_bytes, pdf_url=clean_url, max_pages=max_pages)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to parse PDF: {exc}") from exc


@app.get("/api/pdf")
async def proxy_source_pdf(
    pdf_url: str = Query(..., description="Official SCI PDF URL to display inline"),
) -> Response:
    """Serve the official source PDF inline for side-by-side verification in the UI."""
    clean_url, pdf_bytes = await _get_pdf_cached(pdf_url)
    filename = Path(clean_url).name or "cause_list.pdf"
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{filename}"'},
    )
