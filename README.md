# SCI Cause List Scraper & Structured Extractor

A lightweight web tool that fetches live Supreme Court of India cause lists from [`sci.gov.in/cause-list/`](https://www.sci.gov.in/cause-list/), automatically syncs changes into **PostgreSQL** via conditional HTTP + SHA-256 checks, parses the linked PDFs into structured, sequentially ordered records, and pushes live updates to the browser alongside the original source PDF.

---

## Why I Built It This Way

The Supreme Court publishes cause list PDFs that look like tables visually, but internally most pages have **no grid lines or cell borders**. Running a standard table extractor (`pdfplumber`) only picks up a merged block on page 1 and misses pages 2 onward, while plain text extraction (`get_text()`) scrambles column order into one flat stream.

To get clean, ordered data without relying on an LLM, the parser reads exact `(x, y)` coordinates of every text line using PyMuPDF, splits each page using the table header's column boundaries, and saves both the document metadata and all sequential matters into PostgreSQL.

---

## System Flow

```mermaid
flowchart LR
    A["sci.gov.in/cause-list/ (Live HTML)"] -->|"BeautifulSoup parses glance table"| B["LiveSyncManager (10m poll + manual)"]
    B -->|"Track active/removed links"| DB[("PostgreSQL (cause_lists & cause_list_items)")]
    B -->|"ETag / Last-Modified / SHA-256 check"| D["SCI Official PDF (api.sci.gov.in)"]
    D -->|"PyMuPDF (x, y) coordinate parser"| E["Structured JSON (SNo sequence, Parties, Advocates, IAs)"]
    E -->|"Atomic save"| DB
    B -->|"SSE push (/api/events)"| G["Center Pane: Live Table / JSON + Export"]
    D -->|"Inline PDF proxy (/api/pdf)"| F["Right Pane: Source PDF Viewer"]
```

---

## Database Schema (PostgreSQL)

Extracted cause lists and individual matters are stored relationally in two tables defined in [schema.sql](schema.sql):

```mermaid
erDiagram
    cause_lists ||--o{ cause_list_items : contains
    cause_lists {
        serial id PK
        text pdf_url UK
        text court_number
        text bench_category
        text sub_category
        text list_kind
        text date_label
        text title
        text subtitle
        text list_reference
        int total_pages
        int pages_parsed
        int total_items
        boolean is_active
        text pdf_etag
        text pdf_last_modified
        text pdf_sha256
        timestamptz last_checked_at
        timestamptz fetched_at
        timestamptz updated_at
    }
    cause_list_items {
        serial id PK
        int cause_list_id FK
        int sequence
        text sno
        boolean is_connected
        text parent_sno
        int page
        text court_header
        text stage
        text case_number
        text section_code
        text petitioner
        text respondent
        jsonb petitioner_advocates
        jsonb respondent_advocates
        jsonb remarks
        jsonb interlocutory_applications
    }
```

---

## How the PDF Parser Keeps Sequence & Structure Intact

Every Cause List PDF uses four vertical column bands (`SNo.`, `Case No.`, `Petitioner / Respondent`, `Petitioner/Respondent Advocate`). The parser walks page 1 through page *N* top-to-bottom:

```mermaid
flowchart TD
    L["Read lines with (x0, y0) via PyMuPDF"] --> H["Detect column x-cutoffs from header row"]
    H --> C1{"x0 in SNo column?"}
    C1 -->|"Yes (e.g. 1, 7.1, 156. + 7)"| NEW["Start new sequential CaseItem"]
    C1 -->|"No"| C2{"x0 in Case No column?"}
    C2 -->|"Yes"| CASE["Append Case No & Section code (e.g. XVII-B)"]
    C2 -->|"No"| C3{"x0 in Party column?"}
    C3 -->|"Before 'Versus'"| PET["Petitioner name"]
    C3 -->|"After 'Versus'"| RESP["Respondent name / Remarks / IA No. list"]
    C3 -->|"x0 in Advocate column"| ADV["Split Petitioner vs Respondent Advocates by Versus y-position"]
```

Key edge cases handled in `parser.py`:
- **Page-break continuation:** Remarks and `IA No.` lines that spill onto the top of the next page attach to the active case until the next serial number appears.
- **Wrapped & combined serial numbers:** Connected cases like `156.7` (`156.` + `7`), `71.10` (`71.1` + `0`), `1604.1` (`1604` + `.1`), and combined lines like `71.5 Connected` are merged back accurately with `is_connected: true` and `parent_sno`.
- **4-digit serial numbers:** Serial numbers `1000+` that merge with the next column in PyMuPDF (e.g., `1046 C.A. No. 13157/2025`, `2234 SLP(C) No. ...`) are split cleanly into `sno` and `case_number` instead of merging into the preceding case.
- **Wrapped words & hyphens:** Lines ending in a hyphen inside words (such as `PETITIONER-IN-` + `PERSON[IMPL]`) join cleanly without extra spaces.

---

## Tech Stack

| Layer | Technology | Why it is used |
| :--- | :--- | :--- |
| **Backend & API** | Python 3.12, FastAPI, Uvicorn | Fast async endpoints, background live-sync task (`LiveSyncManager`), SSE stream, automatic schema validation |
| **Database** | PostgreSQL 16, `psycopg` v3 | Relational storage for cause lists and sequential cases (`JSONB` for advocate/IA lists, `is_active` & SHA-256 change tracking, indexed by `case_number` and `sno`) |
| **Live Web Scraping** | `httpx`, BeautifulSoup4 | Fetches live HTML from `sci.gov.in/cause-list/`, maps the 14 `causelist-glance` columns (`rowspan`-aware), and performs conditional PDF fetches (`If-None-Match` / `If-Modified-Since` + SHA-256) |
| **PDF Parsing** | PyMuPDF (`pymupdf`) | Extracts text lines with exact `(x0, y0, x1, y1)` bounding boxes quickly (parses a ~490-page PDF in a few seconds) |
| **Data Models** | Pydantic v2 | Enforces a clean output contract (`CauseListFeed`, `ExtractedCauseList`, `CaseItem`) |
| **Frontend UI** | Vanilla HTML / CSS / JS | Zero build step; 3-pane workbench with resizable PDF viewer, live SSE auto-updates, sync status badge, search, pagination, and JSON export |
| **Testing** | `pytest` | Verifies HTML table parsing, host allowlist checks, multi-page & 4-digit PDF sequence, live sync SSE broadcast, DB roundtrips, and FastAPI routes |

---

## Project Layout

```text
sci_cause_list/
├── app.py                # FastAPI routes, LiveSyncManager, SSE, DB integration, PDF cache
├── db.py                 # PostgreSQL repository, change tracking & schema initialization
├── schema.sql            # PostgreSQL tables, indexes & safe ALTER TABLE migrations
├── scraper.py            # Live HTML fetcher, conditional PDF fetch & URL host allowlist
├── parser.py             # Spatial (x, y) sequential PDF parser
├── models.py             # Pydantic schemas
├── static/
│   └── index.html        # 3-pane UI (Index + Table/JSON + Resizable Source PDF + SSE)
├── tests/
│   └── test_cause_list.py
├── docker-compose.yml    # One-command local PostgreSQL 16 container
├── .env.example          # Sample DATABASE_URL & live sync configuration
├── pyproject.toml
└── run.bat               # Windows shortcut to start server or run tests
```

---

## Setup & Usage (Windows)

### 1. Start PostgreSQL

**Option A — Using Docker (easiest):**
```powershell
docker compose up -d
```

**Option B — Existing PostgreSQL server:**
Copy `.env.example` to `.env` and set `DATABASE_URL` (and optional live-sync settings):
```text
DATABASE_URL=postgresql://user:password@host:5432/sci_cause_list
SYNC_ENABLED=true
SYNC_ON_STARTUP=true
SYNC_INTERVAL_SECONDS=600
AUTO_PARSE_NEW_PDFS=true
```
*(Tables and migrations are applied automatically from `schema.sql` when the app starts. If PostgreSQL is offline, the app still runs and flags `PostgreSQL: offline` in the header.)*

### 2. Install & Run

```powershell
# Create virtual environment and install dependencies (first time only)
python -m venv .venv
.\.venv\Scripts\pip.exe install -e ".[dev]"

# Start the web app
.\run
```

Open **http://127.0.0.1:8000** in your browser.

To run the test suite:

```powershell
.\run test
```

---

## API Endpoints

- `GET /api/cause-lists?refresh=false` — Fetches live HTML from `https://www.sci.gov.in/cause-list/`, syncs active/removed links in `cause_lists`, and returns published PDFs.
- `GET /api/extract?pdf_url=<url>&max_pages=<n>&refresh=false` — Serves from PostgreSQL if already parsed; otherwise parses the PDF into sequential JSON and saves all items + HTTP validators/SHA-256 to PostgreSQL.
- `GET /api/pdf?pdf_url=<url>&refresh=false` — Streams the official PDF inline so the browser can render it next to the extracted table.
- `GET /api/db-status` — Returns PostgreSQL connection state, live link count, and total stored lists/cases.
- `GET /api/stored` — Lists all cause lists currently stored in PostgreSQL (including `is_active`, `pdf_sha256`, and `last_checked_at`).
- `GET /api/sync-status` — Returns background live-sync configuration, last/next sync timestamps, and latest detected changes.
- `POST /api/sync-now?force=false` — Runs an immediate sync check against `sci.gov.in`, updates PostgreSQL on new/changed/removed PDFs, and notifies connected clients.
- `GET /api/events` — Server-Sent Events (`text/event-stream`) endpoint pushing live `sync_status` and `feed_updated` events to open browser tabs.

> **Security & Caching Notes:** Only HTTPS URLs on official Supreme Court / S3WaaS hosts (`api.sci.gov.in`, `webapi.sci.gov.in`, `www.sci.gov.in`, `sci.gov.in`, `cdn.s3waas.gov.in`) are accepted. Background polling runs every 10 minutes by default (`SYNC_INTERVAL_SECONDS=600`) using conditional HTTP requests (`If-None-Match` / `If-Modified-Since`) and SHA-256 hashing so unchanged PDFs aren't re-parsed while in-place updates are automatically detected, saved, and pushed to open UIs. Clicking **Refresh Live** triggers `POST /api/sync-now?force=true` to bypass caches and re-sync immediately.
