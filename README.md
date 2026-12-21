# SCI Cause List Scraper & Structured Extractor

A lightweight web tool that fetches live Supreme Court of India cause lists from [`sci.gov.in/cause-list/`](https://www.sci.gov.in/cause-list/), parses the linked PDFs into structured, sequentially ordered records stored in **PostgreSQL**, and displays the extracted data side-by-side with the original source PDF.

---

## Why I Built It This Way

The Supreme Court publishes cause list PDFs that look like tables visually, but internally most pages have **no grid lines or cell borders**. Running a standard table extractor (`pdfplumber`) only picks up a merged block on page 1 and misses pages 2 onward, while plain text extraction (`get_text()`) scrambles column order into one flat stream.

To get clean, ordered data without relying on an LLM, the parser reads exact `(x, y)` coordinates of every text line using PyMuPDF, splits each page using the table header's column boundaries, and saves both the document metadata and all sequential matters into PostgreSQL.

---

## System Flow

```mermaid
flowchart LR
    A["sci.gov.in/cause-list/ (Live HTML)"] -->|"BeautifulSoup parses glance table"| B["Available Date & PDF Links"]
    B -->|"Upsert metadata"| DB[("PostgreSQL (cause_lists & cause_list_items)")]
    B -->|"User clicks a date"| C["FastAPI Backend (/api/extract & /api/pdf)"]
    C -->|"Check DB first; else download + parse"| D["SCI Official PDF (api.sci.gov.in)"]
    D -->|"PyMuPDF (x, y) coordinate parser"| E["Structured JSON (SNo sequence, Parties, Advocates, IAs)"]
    E -->|"Atomic save"| DB
    C -->|"Inline PDF proxy"| F["Right Pane: Source PDF Viewer"]
    E --> G["Center Pane: Searchable Table / JSON + Export"]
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
- **Wrapped sub-serial numbers:** Connected cases like `156.7` often wrap across two lines (`156.` then `7`) with `Connected` in the next column; these merge back into `sno: "156.7"` with `is_connected: true` and `parent_sno: "156"`.
- **Wrapped words & hyphens:** Lines ending in a hyphen inside words (such as `PETITIONER-IN-` + `PERSON[IMPL]`) join cleanly without extra spaces.

---

## Tech Stack

| Layer | Technology | Why it is used |
| :--- | :--- | :--- |
| **Backend & API** | Python 3.12, FastAPI, Uvicorn | Fast async endpoints, automatic schema validation, serves static UI |
| **Database** | PostgreSQL 16, `psycopg` v3 | Relational storage for cause lists and sequential cases (`JSONB` for advocate/IA lists, indexed by `case_number` and `sno`) |
| **Live Web Scraping** | `httpx`, BeautifulSoup4 | Fetches live HTML from `sci.gov.in/cause-list/` and maps the 14 `causelist-glance` columns (`rowspan`-aware) |
| **PDF Parsing** | PyMuPDF (`pymupdf`) | Extracts text lines with exact `(x0, y0, x1, y1)` bounding boxes quickly (parses a ~490-page PDF in a few seconds) |
| **Data Models** | Pydantic v2 | Enforces a clean output contract (`CauseListFeed`, `ExtractedCauseList`, `CaseItem`) |
| **Frontend UI** | Vanilla HTML / CSS / JS | Zero build step; 3-pane workbench with resizable PDF viewer, search, pagination, and JSON export |
| **Testing** | `pytest` | Verifies HTML table parsing, host allowlist checks, multi-page PDF sequence, DB roundtrips, and FastAPI routes |

---

## Project Layout

```text
sci_cause_list/
├── app.py                # FastAPI routes, DB integration, PDF cache
├── db.py                 # PostgreSQL repository & schema initialization
├── schema.sql            # PostgreSQL tables & indexes
├── scraper.py            # Live HTML fetcher & URL host allowlist
├── parser.py             # Spatial (x, y) sequential PDF parser
├── models.py             # Pydantic schemas
├── static/
│   └── index.html        # 3-pane UI (Index + Table/JSON + Resizable Source PDF)
├── tests/
│   └── test_cause_list.py
├── docker-compose.yml    # One-command local PostgreSQL 16 container
├── .env.example          # Sample DATABASE_URL configuration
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
Copy `.env.example` to `.env` and set `DATABASE_URL`:
```text
DATABASE_URL=postgresql://user:password@host:5432/sci_cause_list
```
*(Tables are created automatically from `schema.sql` when the app starts. If PostgreSQL is offline, the app still runs and flags `PostgreSQL: offline` in the header.)*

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

- `GET /api/cause-lists?refresh=false` — Fetches live HTML from `https://www.sci.gov.in/cause-list/`, upserts links into `cause_lists`, and returns published PDFs.
- `GET /api/extract?pdf_url=<url>&max_pages=<n>&refresh=false` — Serves from PostgreSQL if already parsed; otherwise parses the PDF into sequential JSON and saves all items to PostgreSQL.
- `GET /api/pdf?pdf_url=<url>` — Streams the official PDF inline so the browser can render it next to the extracted table.
- `GET /api/db-status` — Returns PostgreSQL connection state and total stored lists/cases.
- `GET /api/stored` — Lists all cause lists currently stored in PostgreSQL.

> **Security & Caching Notes:** Only HTTPS URLs on official Supreme Court / S3WaaS hosts (`api.sci.gov.in`, `webapi.sci.gov.in`, `www.sci.gov.in`, `sci.gov.in`, `cdn.s3waas.gov.in`) are accepted. Clicking **Refresh Live** passes `refresh=true` to bypass both the in-memory PDF cache and stored DB cache so any in-place updates on SCI are re-fetched and re-saved.
