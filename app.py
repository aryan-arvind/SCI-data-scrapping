"""FastAPI application for live SCI Cause List fetching, PostgreSQL storage, live sync, and UI."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
from typing import Any, AsyncIterator

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from db import Database, _load_dotenv_if_present
from models import CauseListFeed, ExtractedCauseList
from parser import parse_cause_list_pdf
from scraper import (
    fetch_live_cause_list_feed,
    fetch_pdf_conditional,
    validate_sci_pdf_url,
)

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

_load_dotenv_if_present()

DEFAULT_SYNC_INTERVAL_SECONDS = 600  # 10 minutes


def _get_sync_interval_seconds() -> int:
    raw = os.getenv("SYNC_INTERVAL_SECONDS", str(DEFAULT_SYNC_INTERVAL_SECONDS))
    try:
        return max(0, int(raw))
    except ValueError:
        return DEFAULT_SYNC_INTERVAL_SECONDS


def _env_flag(name: str, default: bool = True) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() not in {"0", "false", "no", "off"}


db = Database()


@dataclass
class CachedPdf:
    content: bytes
    etag: str | None = None
    last_modified: str | None = None
    sha256: str | None = None


# Bounded in-memory cache so the UI's PDF iframe + JSON extractor share one download
_PDF_CACHE: dict[str, CachedPdf] = {}
MAX_CACHED_PDFS = 10


def _cache_put(
    clean_url: str,
    content: bytes,
    *,
    etag: str | None = None,
    last_modified: str | None = None,
    sha256: str | None = None,
) -> CachedPdf:
    if len(_PDF_CACHE) >= MAX_CACHED_PDFS and clean_url not in _PDF_CACHE:
        oldest_key = next(iter(_PDF_CACHE))
        del _PDF_CACHE[oldest_key]
    entry = CachedPdf(
        content=content,
        etag=etag,
        last_modified=last_modified,
        sha256=sha256 or hashlib.sha256(content).hexdigest(),
    )
    _PDF_CACHE[clean_url] = entry
    return entry


async def _get_pdf_cached(pdf_url: str, force_refresh: bool = False) -> tuple[str, CachedPdf]:
    try:
        clean_url = validate_sci_pdf_url(pdf_url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if not force_refresh and clean_url in _PDF_CACHE:
        return clean_url, _PDF_CACHE[clean_url]

    try:
        result = await fetch_pdf_conditional(clean_url)
        assert result.content is not None
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Failed to fetch PDF from SCI: {exc}") from exc

    entry = _cache_put(
        clean_url,
        result.content,
        etag=result.etag,
        last_modified=result.last_modified,
        sha256=result.sha256,
    )
    return clean_url, entry


class LiveSyncManager:
    """Periodically polls sci.gov.in, updates PostgreSQL on change, and pushes SSE events."""

    def __init__(self, database: Database) -> None:
        self.database = database
        self.interval_seconds = _get_sync_interval_seconds()
        self.enabled = _env_flag("SYNC_ENABLED", True) and self.interval_seconds > 0
        self.auto_parse_new = _env_flag("AUTO_PARSE_NEW_PDFS", True)
        self._lock = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()
        self._subscribers: set[asyncio.Queue[tuple[str, dict[str, Any]]]] = set()
        self._known_live_urls: set[str] | None = None

        self.syncing = False
        self.last_sync_at: str | None = None
        self.next_sync_at: str | None = None
        self.last_error: str | None = None
        self.last_added: list[str] = []
        self.last_updated: list[str] = []
        self.last_removed: list[str] = []
        self.total_syncs = 0

    def status_snapshot(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "interval_seconds": self.interval_seconds,
            "syncing": self.syncing,
            "last_sync_at": self.last_sync_at,
            "next_sync_at": self.next_sync_at,
            "last_error": self.last_error,
            "last_added": self.last_added,
            "last_updated": self.last_updated,
            "last_removed": self.last_removed,
            "total_syncs": self.total_syncs,
            "subscribers": len(self._subscribers),
        }

    def subscribe(self) -> asyncio.Queue[tuple[str, dict[str, Any]]]:
        queue: asyncio.Queue[tuple[str, dict[str, Any]]] = asyncio.Queue(maxsize=32)
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[tuple[str, dict[str, Any]]]) -> None:
        self._subscribers.discard(queue)

    def broadcast(self, event_name: str, payload: dict[str, Any]) -> None:
        stale: list[asyncio.Queue[tuple[str, dict[str, Any]]]] = []
        for q in list(self._subscribers):
            try:
                q.put_nowait((event_name, payload))
            except asyncio.QueueFull:
                stale.append(q)
        for q in stale:
            self._subscribers.discard(q)

    def _schedule_next(self) -> None:
        if self.enabled and self.interval_seconds > 0:
            nxt = datetime.now(timezone.utc) + timedelta(seconds=self.interval_seconds)
            self.next_sync_at = nxt.isoformat()
        else:
            self.next_sync_at = None

    async def sync_once(self, *, force: bool = False) -> dict[str, Any]:
        """Fetch live SCI feed, check for added/removed/changed PDFs, save to DB, and notify UI."""
        async with self._lock:
            self.syncing = True
            self.broadcast("sync_status", self.status_snapshot())
            added_urls: list[str] = []
            updated_urls: list[str] = []
            removed_urls: list[str] = []
            total_links = 0

            try:
                feed = await fetch_live_cause_list_feed()
                total_links = feed.total_links
                live_urls = [lk.pdf_url for lk in feed.links]
                live_set = set(live_urls)

                sync_res = self.database.sync_feed_links(feed.links)
                if sync_res["saved"]:
                    added_urls = sync_res["added_urls"]
                    removed_urls = sync_res["removed_urls"]
                elif self._known_live_urls is not None:
                    added_urls = [u for u in live_urls if u not in self._known_live_urls]
                    removed_urls = sorted(self._known_live_urls - live_set) if live_urls else []
                self._known_live_urls = live_set

                for pdf_url in live_urls:
                    try:
                        clean_url = validate_sci_pdf_url(pdf_url)
                    except ValueError:
                        continue

                    meta = self.database.get_pdf_metadata(clean_url)
                    is_stored_complete = bool(
                        meta
                        and meta.get("total_pages")
                        and meta.get("pages_parsed")
                        and meta["pages_parsed"] >= meta["total_pages"]
                    )
                    should_fetch = force or is_stored_complete or (
                        self.auto_parse_new and not is_stored_complete
                    )
                    if not should_fetch:
                        continue

                    etag = None if force else (meta.get("pdf_etag") if meta else None)
                    last_mod = None if force else (meta.get("pdf_last_modified") if meta else None)
                    old_sha = meta.get("pdf_sha256") if meta else None
                    if not old_sha and clean_url in _PDF_CACHE:
                        old_sha = _PDF_CACHE[clean_url].sha256

                    try:
                        fetch_res = await fetch_pdf_conditional(
                            clean_url,
                            etag=etag,
                            last_modified=last_mod,
                        )
                    except Exception:
                        continue

                    if fetch_res.not_modified:
                        self.database.touch_pdf_checked(
                            clean_url,
                            etag=fetch_res.etag,
                            last_modified=fetch_res.last_modified,
                        )
                        continue

                    if fetch_res.content is None:
                        continue

                    new_sha = fetch_res.sha256
                    unchanged_hash = bool(old_sha and new_sha == old_sha and is_stored_complete)
                    if unchanged_hash and not force:
                        self.database.touch_pdf_checked(
                            clean_url,
                            etag=fetch_res.etag,
                            last_modified=fetch_res.last_modified,
                        )
                        continue

                    # Update in-memory PDF cache so the iframe serves fresh bytes immediately
                    _cache_put(
                        clean_url,
                        fetch_res.content,
                        etag=fetch_res.etag,
                        last_modified=fetch_res.last_modified,
                        sha256=new_sha,
                    )

                    extracted = await asyncio.to_thread(
                        parse_cause_list_pdf,
                        fetch_res.content,
                        pdf_url=clean_url,
                    )
                    extracted.pdf_sha256 = new_sha
                    extracted.updated_at = datetime.now(timezone.utc).isoformat()
                    self.database.save_extracted_cause_list(
                        extracted,
                        etag=fetch_res.etag,
                        last_modified=fetch_res.last_modified,
                        sha256=new_sha,
                    )

                    if old_sha and new_sha != old_sha:
                        updated_urls.append(clean_url)
                    elif force and clean_url not in added_urls:
                        updated_urls.append(clean_url)
                    elif clean_url not in added_urls and not is_stored_complete:
                        updated_urls.append(clean_url)

                self.last_sync_at = datetime.now(timezone.utc).isoformat()
                self.last_error = None
                self.last_added = added_urls
                self.last_updated = updated_urls
                self.last_removed = removed_urls
                self.total_syncs += 1
            except Exception as exc:
                self.last_sync_at = datetime.now(timezone.utc).isoformat()
                self.last_error = str(exc)
            finally:
                self.syncing = False
                self._schedule_next()
                snapshot = self.status_snapshot()
                self.broadcast("sync_status", snapshot)

            changed = bool(added_urls or updated_urls or removed_urls)
            if changed or force:
                self.broadcast(
                    "feed_updated",
                    {
                        "fetched_at": self.last_sync_at,
                        "total_links": total_links,
                        "added_urls": added_urls,
                        "updated_urls": updated_urls,
                        "removed_urls": removed_urls,
                        "db_status": self.database.get_status(),
                    },
                )
            return {
                **snapshot,
                "total_links": total_links,
                "changed": changed,
            }

    async def _run_loop(self) -> None:
        if _env_flag("SYNC_ON_STARTUP", True):
            await asyncio.sleep(1.5)
            await self.sync_once(force=False)
        else:
            self._schedule_next()

        while not self._stop_event.is_set():
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self.interval_seconds)
                break
            except asyncio.TimeoutError:
                await self.sync_once(force=False)

    def start(self) -> None:
        if not self.enabled or self._task is not None:
            return
        self._stop_event.clear()
        self._schedule_next()
        self._task = asyncio.create_task(self._run_loop(), name="sci-live-sync")

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None


sync_manager = LiveSyncManager(db)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.init_schema()
    sync_manager.start()
    try:
        yield
    finally:
        await sync_manager.stop()


app = FastAPI(
    title="SCI Live Cause List Extractor",
    version="0.3.0",
    lifespan=lifespan,
)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/", include_in_schema=False)
async def home() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/db-status")
async def get_db_status() -> dict[str, Any]:
    """Report PostgreSQL connection status and stored row counts."""
    return db.get_status()


@app.get("/api/sync-status")
async def get_sync_status() -> dict[str, Any]:
    """Report background live-sync configuration and latest run status."""
    return sync_manager.status_snapshot()


@app.post("/api/sync-now")
async def trigger_sync_now(
    force: bool = Query(False, description="Force re-download and re-parse of all live PDFs"),
) -> dict[str, Any]:
    """Run an immediate sync check against sci.gov.in and update PostgreSQL."""
    return await sync_manager.sync_once(force=force)


@app.get("/api/events")
async def stream_events() -> StreamingResponse:
    """Server-Sent Events stream pushing live SCI sync & change notifications to the UI."""
    queue = sync_manager.subscribe()

    async def event_generator() -> AsyncIterator[str]:
        try:
            init_data = json.dumps(sync_manager.status_snapshot())
            yield f"event: sync_status\ndata: {init_data}\n\n"
            while True:
                try:
                    event_name, payload = await asyncio.wait_for(queue.get(), timeout=20.0)
                    yield f"event: {event_name}\ndata: {json.dumps(payload)}\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        except asyncio.CancelledError:
            pass
        finally:
            sync_manager.unsubscribe(queue)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/api/stored")
async def get_stored_cause_lists() -> dict[str, Any]:
    """List Cause Lists currently persisted in PostgreSQL."""
    return {"lists": db.list_stored_cause_lists()}


@app.get("/api/cause-lists", response_model=CauseListFeed)
async def get_live_cause_lists(
    refresh: bool = Query(False, description="Clear cached PDFs when refreshing live index"),
) -> CauseListFeed:
    """Fetch live available Cause List PDFs from sci.gov.in and persist link metadata."""
    if refresh:
        _PDF_CACHE.clear()
    try:
        feed = await fetch_live_cause_list_feed()
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Could not fetch live data from sci.gov.in/cause-list/: {exc}",
        ) from exc

    db.sync_feed_links(feed.links)
    return feed


@app.get("/api/extract", response_model=ExtractedCauseList)
async def extract_cause_list(
    pdf_url: str = Query(..., description="Official SCI PDF URL to extract"),
    max_pages: int | None = Query(None, ge=1, description="Optional page limit for quick preview"),
    refresh: bool = Query(False, description="Bypass stored DB/cache and re-fetch from SCI"),
) -> ExtractedCauseList:
    """Return stored extraction from PostgreSQL if complete, otherwise fetch, parse, and save."""
    try:
        clean_url = validate_sci_pdf_url(pdf_url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if not refresh:
        stored = db.get_extracted_cause_list(clean_url, max_pages=max_pages)
        if stored is not None:
            return stored

    clean_url, cached = await _get_pdf_cached(clean_url, force_refresh=refresh)
    try:
        extracted = await asyncio.to_thread(
            parse_cause_list_pdf,
            cached.content,
            pdf_url=clean_url,
            max_pages=max_pages,
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to parse PDF: {exc}") from exc

    extracted.pdf_sha256 = cached.sha256
    extracted.updated_at = datetime.now(timezone.utc).isoformat()
    db.save_extracted_cause_list(
        extracted,
        etag=cached.etag,
        last_modified=cached.last_modified,
        sha256=cached.sha256,
    )
    return extracted


@app.get("/api/pdf")
async def proxy_source_pdf(
    pdf_url: str = Query(..., description="Official SCI PDF URL to display inline"),
    refresh: bool = Query(False, description="Force re-download of the PDF from SCI"),
) -> Response:
    """Serve the official source PDF inline for side-by-side verification in the UI."""
    clean_url, cached = await _get_pdf_cached(pdf_url, force_refresh=refresh)
    filename = Path(clean_url).name or "cause_list.pdf"
    headers = {"Content-Disposition": f'inline; filename="{filename}"'}
    if cached.sha256:
        headers["ETag"] = f'"{cached.sha256}"'
    return Response(
        content=cached.content,
        media_type="application/pdf",
        headers=headers,
    )
