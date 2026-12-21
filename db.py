"""PostgreSQL persistence layer for SCI Cause Lists and sequential CaseItems."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from models import CaseItem, CauseListLink, ExtractedCauseList

DEFAULT_DATABASE_URL = "postgresql://postgres:postgres@localhost:5432/sci_cause_list"
SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"


def _load_dotenv_if_present() -> None:
    env_file = Path(__file__).resolve().parent / ".env"
    if not env_file.exists():
        return
    for raw in env_file.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def get_database_url() -> str:
    _load_dotenv_if_present()
    return os.getenv("DATABASE_URL", DEFAULT_DATABASE_URL)


class Database:
    """Thin, synchronous PostgreSQL repository with graceful offline fallback."""

    def __init__(self, dsn: str | None = None) -> None:
        self.dsn = dsn or get_database_url()
        self.last_error: str | None = None

    def _connect(self) -> psycopg.Connection[Any]:
        return psycopg.connect(self.dsn, connect_timeout=3, row_factory=dict_row)

    def init_schema(self) -> bool:
        """Ensure PostgreSQL tables and indexes exist."""
        sql = SCHEMA_PATH.read_text(encoding="utf-8")
        try:
            with self._connect() as conn:
                with conn.cursor() as cur:
                    cur.execute(sql)
                conn.commit()
            self.last_error = None
            return True
        except Exception as exc:
            self.last_error = str(exc)
            return False

    def get_status(self) -> dict[str, Any]:
        """Return PostgreSQL connection health and stored record counts."""
        try:
            with self._connect() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT
                          (SELECT COUNT(*) FROM cause_lists WHERE total_items IS NOT NULL) AS stored_lists,
                          (SELECT COUNT(*) FROM cause_lists WHERE is_active = TRUE) AS live_links,
                          (SELECT COUNT(*) FROM cause_list_items) AS stored_items
                        """
                    )
                    row = cur.fetchone() or {"stored_lists": 0, "live_links": 0, "stored_items": 0}
            self.last_error = None
            return {
                "connected": True,
                "stored_lists": int(row["stored_lists"]),
                "live_links": int(row["live_links"]),
                "stored_items": int(row["stored_items"]),
                "error": None,
            }
        except Exception as exc:
            self.last_error = str(exc)
            return {
                "connected": False,
                "stored_lists": 0,
                "live_links": 0,
                "stored_items": 0,
                "error": str(exc),
            }

    def sync_feed_links(self, links: list[CauseListLink]) -> dict[str, Any]:
        """Upsert live Cause List links and report added/removed URLs."""
        live_urls = [lk.pdf_url for lk in links]
        try:
            with self._connect() as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT pdf_url FROM cause_lists WHERE is_active = TRUE")
                    prev_active = {row["pdf_url"] for row in cur.fetchall()}

                    cur.execute("SELECT pdf_url FROM cause_lists")
                    existing_all = {row["pdf_url"] for row in cur.fetchall()}

                    if links:
                        cur.executemany(
                            """
                            INSERT INTO cause_lists (
                                pdf_url, court_number, bench_category, sub_category,
                                list_kind, date_label, is_active, last_checked_at,
                                fetched_at, updated_at
                            )
                            VALUES (%s, %s, %s, %s, %s, %s, TRUE, NOW(), NOW(), NOW())
                            ON CONFLICT (pdf_url) DO UPDATE SET
                                court_number    = EXCLUDED.court_number,
                                bench_category  = EXCLUDED.bench_category,
                                sub_category    = EXCLUDED.sub_category,
                                list_kind       = EXCLUDED.list_kind,
                                date_label      = EXCLUDED.date_label,
                                is_active       = TRUE,
                                last_checked_at = NOW(),
                                fetched_at      = NOW()
                            """,
                            [
                                (
                                    lk.pdf_url,
                                    lk.court_number,
                                    lk.bench_category,
                                    lk.sub_category,
                                    lk.list_kind,
                                    lk.date_label,
                                )
                                for lk in links
                            ],
                        )
                        cur.execute(
                            """
                            UPDATE cause_lists
                            SET is_active = FALSE, last_checked_at = NOW()
                            WHERE is_active = TRUE AND NOT (pdf_url = ANY(%s))
                            """,
                            (live_urls,),
                        )
                conn.commit()
            self.last_error = None
            live_set = set(live_urls)
            added = [u for u in live_urls if u not in prev_active]
            brand_new = [u for u in live_urls if u not in existing_all]
            removed = sorted(prev_active - live_set) if live_urls else []
            return {
                "saved": True,
                "added_urls": added,
                "brand_new_urls": brand_new,
                "removed_urls": removed,
            }
        except Exception as exc:
            self.last_error = str(exc)
            return {
                "saved": False,
                "added_urls": [],
                "brand_new_urls": [],
                "removed_urls": [],
            }

    def save_feed_links(self, links: list[CauseListLink]) -> bool:
        """Upsert live Cause List metadata links discovered from sci.gov.in."""
        if not links:
            return True
        return bool(self.sync_feed_links(links)["saved"])

    def get_pdf_metadata(self, pdf_url: str) -> dict[str, Any] | None:
        """Fetch stored HTTP validators, hash, and parse state for a PDF URL."""
        try:
            with self._connect() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT pdf_url, pdf_etag, pdf_last_modified, pdf_sha256,
                               total_pages, pages_parsed, total_items,
                               last_checked_at, updated_at
                        FROM cause_lists
                        WHERE pdf_url = %s
                        """,
                        (pdf_url,),
                    )
                    row = cur.fetchone()
            self.last_error = None
            return dict(row) if row else None
        except Exception as exc:
            self.last_error = str(exc)
            return None

    def touch_pdf_checked(
        self,
        pdf_url: str,
        *,
        etag: str | None = None,
        last_modified: str | None = None,
    ) -> bool:
        """Update last_checked_at (and optional validators) when a PDF is unchanged."""
        try:
            with self._connect() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        UPDATE cause_lists
                        SET last_checked_at   = NOW(),
                            pdf_etag          = COALESCE(%s, pdf_etag),
                            pdf_last_modified = COALESCE(%s, pdf_last_modified)
                        WHERE pdf_url = %s
                        """,
                        (etag, last_modified, pdf_url),
                    )
                conn.commit()
            self.last_error = None
            return True
        except Exception as exc:
            self.last_error = str(exc)
            return False

    def save_extracted_cause_list(
        self,
        extracted: ExtractedCauseList,
        *,
        etag: str | None = None,
        last_modified: str | None = None,
        sha256: str | None = None,
    ) -> bool:
        """Atomically store/update a parsed Cause List and all its sequential items."""
        pdf_sha = sha256 or extracted.pdf_sha256
        try:
            with self._connect() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO cause_lists (
                            pdf_url, title, subtitle, list_reference, notice,
                            total_pages, pages_parsed, total_items,
                            pdf_etag, pdf_last_modified, pdf_sha256,
                            is_active, last_checked_at, updated_at
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, TRUE, NOW(), NOW())
                        ON CONFLICT (pdf_url) DO UPDATE SET
                            title             = EXCLUDED.title,
                            subtitle          = EXCLUDED.subtitle,
                            list_reference    = EXCLUDED.list_reference,
                            notice            = EXCLUDED.notice,
                            total_pages       = EXCLUDED.total_pages,
                            pages_parsed      = EXCLUDED.pages_parsed,
                            total_items       = EXCLUDED.total_items,
                            pdf_etag          = COALESCE(EXCLUDED.pdf_etag, cause_lists.pdf_etag),
                            pdf_last_modified = COALESCE(EXCLUDED.pdf_last_modified, cause_lists.pdf_last_modified),
                            pdf_sha256        = COALESCE(EXCLUDED.pdf_sha256, cause_lists.pdf_sha256),
                            last_checked_at   = NOW(),
                            updated_at        = NOW()
                        RETURNING id
                        """,
                        (
                            extracted.pdf_url,
                            extracted.title,
                            extracted.subtitle,
                            extracted.list_reference,
                            extracted.notice,
                            extracted.total_pages,
                            extracted.pages_parsed,
                            extracted.total_items,
                            etag,
                            last_modified,
                            pdf_sha,
                        ),
                    )
                    cause_list_id = cur.fetchone()["id"]

                    cur.execute(
                        "DELETE FROM cause_list_items WHERE cause_list_id = %s",
                        (cause_list_id,),
                    )

                    if extracted.items:
                        cur.executemany(
                            """
                            INSERT INTO cause_list_items (
                                cause_list_id, sequence, sno, is_connected, parent_sno,
                                page, court_header, stage, case_number, section_code,
                                petitioner, respondent, petitioner_advocates,
                                respondent_advocates, remarks, interlocutory_applications
                            )
                            VALUES (
                                %s, %s, %s, %s, %s,
                                %s, %s, %s, %s, %s,
                                %s, %s, %s,
                                %s, %s, %s
                            )
                            """,
                            [
                                (
                                    cause_list_id,
                                    it.sequence,
                                    it.sno,
                                    it.is_connected,
                                    it.parent_sno,
                                    it.page,
                                    it.court_header,
                                    it.stage,
                                    it.case_number,
                                    it.section_code,
                                    it.petitioner,
                                    it.respondent,
                                    Jsonb(it.petitioner_advocates),
                                    Jsonb(it.respondent_advocates),
                                    Jsonb(it.remarks),
                                    Jsonb(it.interlocutory_applications),
                                )
                                for it in extracted.items
                            ],
                        )
                conn.commit()
            self.last_error = None
            return True
        except Exception as exc:
            self.last_error = str(exc)
            return False

    def get_extracted_cause_list(
        self, pdf_url: str, max_pages: int | None = None
    ) -> ExtractedCauseList | None:
        """Load a previously extracted Cause List from PostgreSQL if sufficient pages are stored."""
        try:
            with self._connect() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT id, pdf_url, title, subtitle, list_reference, notice,
                               total_pages, pages_parsed, total_items,
                               pdf_sha256, updated_at
                        FROM cause_lists
                        WHERE pdf_url = %s AND pages_parsed IS NOT NULL
                        """,
                        (pdf_url,),
                    )
                    header = cur.fetchone()
                    if not header:
                        return None

                    total_pages = header["total_pages"] or 0
                    pages_parsed = header["pages_parsed"] or 0
                    if max_pages is None:
                        if pages_parsed < total_pages:
                            return None
                    else:
                        needed = min(total_pages, max_pages) if total_pages > 0 else max_pages
                        if pages_parsed < needed:
                            return None

                    if max_pages is not None:
                        cur.execute(
                            """
                            SELECT sequence, sno, is_connected, parent_sno, page,
                                   court_header, stage, case_number, section_code,
                                   petitioner, respondent, petitioner_advocates,
                                   respondent_advocates, remarks, interlocutory_applications
                            FROM cause_list_items
                            WHERE cause_list_id = %s AND page <= %s
                            ORDER BY sequence ASC
                            """,
                            (header["id"], max_pages),
                        )
                    else:
                        cur.execute(
                            """
                            SELECT sequence, sno, is_connected, parent_sno, page,
                                   court_header, stage, case_number, section_code,
                                   petitioner, respondent, petitioner_advocates,
                                   respondent_advocates, remarks, interlocutory_applications
                            FROM cause_list_items
                            WHERE cause_list_id = %s
                            ORDER BY sequence ASC
                            """,
                            (header["id"],),
                        )
                    rows = cur.fetchall()

            items = [CaseItem(**row) for row in rows]
            returned_pages = (
                min(total_pages, max_pages) if max_pages is not None else pages_parsed
            )
            upd = header.get("updated_at")
            return ExtractedCauseList(
                pdf_url=header["pdf_url"],
                title=header["title"],
                subtitle=header["subtitle"],
                list_reference=header["list_reference"],
                notice=header["notice"],
                total_pages=total_pages,
                pages_parsed=returned_pages,
                total_items=len(items),
                updated_at=upd.isoformat() if hasattr(upd, "isoformat") else upd,
                pdf_sha256=header.get("pdf_sha256"),
                items=items,
            )
        except Exception as exc:
            self.last_error = str(exc)
            return None

    def list_stored_cause_lists(self) -> list[dict[str, Any]]:
        """List all Cause Lists saved in PostgreSQL."""
        try:
            with self._connect() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT pdf_url, court_number, bench_category, sub_category,
                               list_kind, date_label, title, subtitle, list_reference,
                               total_pages, pages_parsed, total_items,
                               is_active, pdf_sha256, last_checked_at, updated_at
                        FROM cause_lists
                        WHERE total_items IS NOT NULL
                        ORDER BY updated_at DESC
                        """
                    )
                    rows = cur.fetchall()
            self.last_error = None
            return [dict(r) for r in rows]
        except Exception as exc:
            self.last_error = str(exc)
            return []
