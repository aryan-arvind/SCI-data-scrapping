"""Tests for SCI Cause List HTML scraper, spatial PDF parser, and FastAPI endpoints."""

from __future__ import annotations

import pymupdf as fitz
import pytest
from fastapi.testclient import TestClient

from app import app
from parser import parse_cause_list_pdf
from scraper import parse_glance_html, validate_sci_pdf_url

SAMPLE_GLANCE_HTML = """
<table class="causelist-glance no-responsive">
  <tbody>
    <tr>
      <td rowspan="100">ALL COURTS</td>
      <td></td>
      <td><a href="https://api.sci.gov.in/jonew/cl/2026-12-21/M_J_1.pdf">21-12-2026</a></td>
      <td></td><td></td><td></td><td></td><td></td><td></td><td></td><td></td><td></td><td></td><td></td><td></td>
    </tr>
    <tr>
      <td><a href="https://api.sci.gov.in/jonew/cl/advance/2027-01-04/M_J.pdf">04-01-2027</a></td>
      <td></td><td></td><td></td><td></td><td></td><td></td><td></td><td></td><td></td><td></td><td></td><td></td><td></td>
    </tr>
  </tbody>
</table>
"""


def _build_sample_cause_list_pdf() -> bytes:
    doc = fitz.open()
    p1 = doc.new_page()
    p1.insert_text((210, 80), "SUPREME COURT OF INDIA", fontsize=11)
    p1.insert_text((160, 100), "MISCELLANEOUS MATTERS TO BE LISTED ON 04-01-2027", fontsize=10)
    p1.insert_text((220, 118), "ADVANCE LIST - AL/1/2027", fontsize=9)
    p1.insert_text((140, 134), "TENTATIVE LIST OF MATTERS WHICH ARE LIKELY TO BE LISTED.", fontsize=9)

    # Table headers matching SCI layout x-coordinates
    p1.insert_text((43, 178), "SNo. Case No.", fontsize=9)
    p1.insert_text((184, 178), "Petitioner / Respondent", fontsize=9)
    p1.insert_text((426, 172), "Petitioner/Respondent", fontsize=9)
    p1.insert_text((426, 184), "Advocate", fontsize=9)

    # Item 1
    p1.insert_text((43, 200), "1", fontsize=9)
    p1.insert_text((69, 200), "CONMT.PET.(Crl.) No.", fontsize=9)
    p1.insert_text((69, 211), "1/2025", fontsize=9)
    p1.insert_text((69, 222), "XVII-B", fontsize=9)
    p1.insert_text((184, 200), "SUPREME COURT BAR ASSOCIATION", fontsize=9)
    p1.insert_text((426, 200), "PRAGYA BAGHEL- 1841", fontsize=9)
    p1.insert_text((184, 232), "Versus", fontsize=9)
    p1.insert_text((184, 245), "RAKESH KISHORE", fontsize=9)
    p1.insert_text((426, 255), "PETITIONER-IN-", fontsize=9)
    p1.insert_text((426, 266), "PERSON[IMPL]", fontsize=9)
    p1.insert_text((184, 280), "FOR ADMISSION", fontsize=9)
    p1.insert_text((184, 292), "IA No. 290073/2025 -", fontsize=9)
    p1.insert_text((184, 303), "INTERVENTION/IMPLEADMENT", fontsize=9)

    # Item 1.1 Connected (Connected at x=68.9, wrapped SNo 156.\n3 on p2)
    p1.insert_text((43, 340), "1.1", fontsize=9)
    p1.insert_text((69, 340), "Connected", fontsize=9)
    p1.insert_text((69, 352), "SLP(Crl) No. 11932/2026", fontsize=9)
    p1.insert_text((69, 364), "II-B", fontsize=9)
    p1.insert_text((184, 340), "KAMALJEET SINGH", fontsize=9)
    p1.insert_text((426, 340), "DISHA SINGH- 3175", fontsize=9)
    p1.insert_text((184, 368), "Versus", fontsize=9)
    p1.insert_text((184, 380), "STATE OF U.T. CHANDIGARH", fontsize=9)
    p1.insert_text((426, 380), "SHREEKANT TERDAL- 909[R-1]", fontsize=9)

    p2 = doc.new_page()
    p2.insert_text((184, 48), "IA No. 183452/2026 - CONDONATION OF DELAY IN", fontsize=9)
    p2.insert_text((184, 59), "FILING", fontsize=9)
    p2.insert_text((43, 90), "156.", fontsize=9)
    p2.insert_text((43, 100), "7", fontsize=9)
    p2.insert_text((69, 90), "Connected", fontsize=9)
    p2.insert_text((69, 100), "SLP(C) No. 39458/2026", fontsize=9)
    p2.insert_text((69, 111), "IX", fontsize=9)
    p2.insert_text((184, 90), "TEST PETITIONER", fontsize=9)
    p2.insert_text((184, 105), "Versus", fontsize=9)
    p2.insert_text((184, 118), "TEST RESPONDENT", fontsize=9)

    data = doc.tobytes()
    doc.close()
    return data


def test_parse_glance_html_maps_columns_and_rowspan() -> None:
    feed = parse_glance_html(SAMPLE_GLANCE_HTML)
    assert feed.total_links == 2
    first, second = feed.links
    assert first.court_number == "ALL COURTS"
    assert first.bench_category == "JUDGE"
    assert first.sub_category == "MISCELLANEOUS"
    assert first.list_kind == "MAIN"
    assert first.date_label == "21-12-2026"

    assert second.court_number == "ALL COURTS"
    assert second.list_kind == "ADVANCE"
    assert second.date_label == "04-01-2027"
    assert second.pdf_url.endswith("/M_J.pdf")


def test_validate_sci_pdf_url_blocks_untrusted_hosts() -> None:
    ok = validate_sci_pdf_url("https://api.sci.gov.in/jonew/cl/advance/2027-01-04/M_J.pdf")
    assert ok.startswith("https://api.sci.gov.in/")

    with pytest.raises(ValueError):
        validate_sci_pdf_url("https://evil.example.com/test.pdf")

    with pytest.raises(ValueError):
        validate_sci_pdf_url("http://127.0.0.1:8000/secret.pdf")


def test_parse_cause_list_pdf_sequence_columns_and_page_spill() -> None:
    pdf_bytes = _build_sample_cause_list_pdf()
    extracted = parse_cause_list_pdf(pdf_bytes, pdf_url="https://api.sci.gov.in/test.pdf")

    assert extracted.title == "SUPREME COURT OF INDIA"
    assert extracted.list_reference == "ADVANCE LIST - AL/1/2027"
    assert extracted.total_pages == 2
    assert extracted.total_items == 3

    it1, it2, it3 = extracted.items
    assert it1.sequence == 1 and it1.sno == "1"
    assert it1.case_number == "CONMT.PET.(Crl.) No. 1/2025"
    assert it1.section_code == "XVII-B"
    assert it1.petitioner == "SUPREME COURT BAR ASSOCIATION"
    assert it1.respondent == "RAKESH KISHORE"
    assert it1.petitioner_advocates == ["PRAGYA BAGHEL- 1841"]
    assert it1.respondent_advocates == ["PETITIONER-IN-PERSON[IMPL]"]
    assert it1.remarks == ["FOR ADMISSION"]
    assert it1.interlocutory_applications == [
        "IA No. 290073/2025 - INTERVENTION/IMPLEADMENT"
    ]

    assert it2.sequence == 2 and it2.sno == "1.1"
    assert it2.case_number == "SLP(Crl) No. 11932/2026"
    assert it2.is_connected is True and it2.parent_sno == "1"
    assert it2.interlocutory_applications == [
        "IA No. 183452/2026 - CONDONATION OF DELAY IN FILING"
    ]

    assert it3.sequence == 3 and it3.sno == "156.7"
    assert it3.is_connected is True and it3.parent_sno == "156"
    assert it3.case_number == "SLP(C) No. 39458/2026"
    assert it3.section_code == "IX"


def test_ui_home_and_bad_pdf_url_rejected() -> None:
    client = TestClient(app)
    resp = client.get("/")
    assert resp.status_code == 200
    assert "SCI Cause List" in resp.text

    bad = client.get("/api/extract", params={"pdf_url": "https://example.com/x.pdf"})
    assert bad.status_code == 400


def test_db_status_and_stored_endpoints_graceful_offline() -> None:
    client = TestClient(app)
    st = client.get("/api/db-status")
    assert st.status_code == 200
    payload = st.json()
    assert "connected" in payload
    assert "stored_lists" in payload
    assert "stored_items" in payload

    stored = client.get("/api/stored")
    assert stored.status_code == 200
    assert "lists" in stored.json()


def test_database_save_and_read_roundtrip(monkeypatch: pytest.MonkeyPatch) -> None:
    import db as db_mod

    state_store: dict[str, object] = {}

    class FakeCursor:
        def __init__(self) -> None:
            self.result: object = None

        def __enter__(self) -> "FakeCursor":
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def execute(self, sql: str, params: tuple | None = None) -> None:
            s = " ".join(sql.split()).lower()
            if s.startswith("insert into cause_lists"):
                assert params is not None
                state_store["header"] = {
                    "id": 1,
                    "pdf_url": params[0],
                    "title": params[1],
                    "subtitle": params[2],
                    "list_reference": params[3],
                    "notice": params[4],
                    "total_pages": params[5],
                    "pages_parsed": params[6],
                    "total_items": params[7],
                }
                self.result = {"id": 1}
            elif s.startswith("delete from cause_list_items"):
                state_store["items"] = []
            elif "from cause_lists where pdf_url" in s:
                self.result = state_store.get("header")
            elif "from cause_list_items" in s:
                items = list(state_store.get("items", []))  # type: ignore[arg-type]
                if params and len(params) == 2:
                    items = [it for it in items if it["page"] <= params[1]]
                self.result = items

        def executemany(self, _sql: str, rows: list[tuple]) -> None:
            saved = []
            for r in rows:
                saved.append(
                    {
                        "sequence": r[1],
                        "sno": r[2],
                        "is_connected": r[3],
                        "parent_sno": r[4],
                        "page": r[5],
                        "court_header": r[6],
                        "stage": r[7],
                        "case_number": r[8],
                        "section_code": r[9],
                        "petitioner": r[10],
                        "respondent": r[11],
                        "petitioner_advocates": r[12].obj,
                        "respondent_advocates": r[13].obj,
                        "remarks": r[14].obj,
                        "interlocutory_applications": r[15].obj,
                    }
                )
            state_store["items"] = saved

        def fetchone(self) -> object:
            return self.result

        def fetchall(self) -> list:
            return list(self.result or [])  # type: ignore[arg-type]

    class FakeConn:
        def __enter__(self) -> "FakeConn":
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def cursor(self) -> FakeCursor:
            return FakeCursor()

        def commit(self) -> None:
            return None

    monkeypatch.setattr(db_mod.psycopg, "connect", lambda *_a, **_kw: FakeConn())

    extracted = parse_cause_list_pdf(
        _build_sample_cause_list_pdf(), pdf_url="https://api.sci.gov.in/test.pdf"
    )
    database = db_mod.Database("postgresql://fake/test")
    assert database.save_extracted_cause_list(extracted) is True

    loaded = database.get_extracted_cause_list("https://api.sci.gov.in/test.pdf")
    assert loaded is not None
    assert loaded.total_items == 3
    assert loaded.items[2].sno == "156.7"
    assert loaded.items[2].is_connected is True

    page1_only = database.get_extracted_cause_list(
        "https://api.sci.gov.in/test.pdf", max_pages=1
    )
    assert page1_only is not None
    assert page1_only.pages_parsed == 1
    assert page1_only.total_items == 2


def test_sync_status_endpoint_and_sse_broadcast(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio
    import app as app_mod
    from models import CauseListFeed, CauseListLink
    from scraper import PdfFetchResult

    client = TestClient(app)
    resp = client.get("/api/sync-status")
    assert resp.status_code == 200
    body = resp.json()
    assert "enabled" in body
    assert "interval_seconds" in body
    assert body["interval_seconds"] == 600

    pdf_bytes = _build_sample_cause_list_pdf()
    sample_url = "https://api.sci.gov.in/jonew/cl/2026-12-21/M_J_1.pdf"

    async def fake_feed() -> CauseListFeed:
        return CauseListFeed(
            source_url="https://www.sci.gov.in/cause-list/",
            fetched_at="2026-12-21T05:00:00+00:00",
            total_links=1,
            links=[
                CauseListLink(
                    court_number="ALL COURTS",
                    bench_category="JUDGE",
                    sub_category="MISCELLANEOUS",
                    list_kind="MAIN",
                    date_label="21-12-2026",
                    pdf_url=sample_url,
                )
            ],
        )

    async def fake_pdf(url: str, **_kw: object) -> PdfFetchResult:
        return PdfFetchResult(
            content=pdf_bytes,
            not_modified=False,
            etag='"v1"',
            last_modified="Mon, 21 Dec 2026 05:00:00 GMT",
            sha256="abc123",
        )

    class FakeDb:
        def sync_feed_links(self, _links: list) -> dict:
            return {"saved": True, "added_urls": [sample_url], "removed_urls": []}

        def get_pdf_metadata(self, _url: str) -> dict | None:
            return {"pdf_etag": '"v0"', "pdf_last_modified": None, "pdf_sha256": "oldhash", "total_pages": 2, "pages_parsed": 2}

        def touch_pdf_checked(self, *_a: object, **_kw: object) -> bool:
            return True

        def save_extracted_cause_list(self, *_a: object, **_kw: object) -> bool:
            return True

        def get_status(self) -> dict:
            return {"connected": True, "stored_lists": 1, "live_links": 1, "stored_items": 3, "error": None}

    monkeypatch.setattr(app_mod, "fetch_live_cause_list_feed", fake_feed)
    monkeypatch.setattr(app_mod, "fetch_pdf_conditional", fake_pdf)

    mgr = app_mod.LiveSyncManager(FakeDb())  # type: ignore[arg-type]
    q = mgr.subscribe()
    res = asyncio.run(mgr.sync_once(force=False))
    assert res["changed"] is True
    assert res["last_added"] == [sample_url]
    assert res["last_updated"] == [sample_url]

    events = []
    while not q.empty():
        events.append(q.get_nowait()[0])
    assert "feed_updated" in events
    mgr.unsubscribe(q)


def test_parse_cause_list_pdf_four_digit_and_wrapped_connected_snos() -> None:
    doc = fitz.open()
    p = doc.new_page()
    p.insert_text((43, 60), "SNo. Case No.", fontsize=9)
    p.insert_text((184, 60), "Petitioner / Respondent", fontsize=9)
    p.insert_text((426, 60), "Advocate", fontsize=9)

    # Combined "71.5 Connected"
    p.insert_text((43, 90), "71.5 Connected", fontsize=9)
    p.insert_text((69, 100), "SLP(C) No. 5127/2018", fontsize=9)
    p.insert_text((69, 110), "IV-B", fontsize=9)
    p.insert_text((184, 90), "PET A", fontsize=9)
    p.insert_text((184, 102), "Versus", fontsize=9)
    p.insert_text((184, 114), "RESP A", fontsize=9)

    # Wrapped "71.1" + "0" -> "71.10"
    p.insert_text((43, 140), "71.1", fontsize=9)
    p.insert_text((43, 150), "0", fontsize=9)
    p.insert_text((69, 140), "Connected", fontsize=9)
    p.insert_text((69, 150), "SLP(C) No. 5123/2018", fontsize=9)
    p.insert_text((69, 160), "IV-B", fontsize=9)
    p.insert_text((184, 140), "PET B", fontsize=9)
    p.insert_text((184, 152), "Versus", fontsize=9)
    p.insert_text((184, 164), "RESP B", fontsize=9)

    # 4-digit combined "1604 SLP(Crl) No. 7115/2026"
    p.insert_text((43, 190), "1604 SLP(Crl) No. 7115/2026", fontsize=9)
    p.insert_text((69, 200), "II-A", fontsize=9)
    p.insert_text((184, 190), "PET C", fontsize=9)
    p.insert_text((184, 202), "Versus", fontsize=9)
    p.insert_text((184, 214), "RESP C", fontsize=9)

    # 4-digit wrapped "1604" + ".1" -> "1604.1"
    p.insert_text((43, 240), "1604", fontsize=9)
    p.insert_text((43, 250), ".1", fontsize=9)
    p.insert_text((69, 240), "Connected", fontsize=9)
    p.insert_text((69, 250), "SLP(Crl) No. 12621/2026", fontsize=9)
    p.insert_text((69, 260), "II-A", fontsize=9)
    p.insert_text((184, 240), "PET D", fontsize=9)
    p.insert_text((184, 252), "Versus", fontsize=9)
    p.insert_text((184, 264), "RESP D", fontsize=9)

    data = doc.tobytes()
    doc.close()

    extracted = parse_cause_list_pdf(data, pdf_url="https://api.sci.gov.in/test4d.pdf")
    assert [it.sno for it in extracted.items] == ["71.5", "71.10", "1604", "1604.1"]
    assert [it.is_connected for it in extracted.items] == [True, True, False, True]
    assert extracted.items[0].case_number == "SLP(C) No. 5127/2018"
    assert extracted.items[1].parent_sno == "71"
    assert extracted.items[2].case_number == "SLP(Crl) No. 7115/2026"
    assert extracted.items[3].case_number == "SLP(Crl) No. 12621/2026"



