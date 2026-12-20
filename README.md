# SCI Cause List Scraper & Structured Extractor

A lightweight web tool that fetches live Supreme Court of India cause lists from [`sci.gov.in/cause-list/`](https://www.sci.gov.in/cause-list/), parses the linked PDFs into structured, sequentially ordered records, and displays the extracted data side-by-side with the original source PDF.

---

## Why I Built It This Way

The Supreme Court publishes cause list PDFs that look like tables visually, but internally most pages have **no grid lines or cell borders**. Running a standard table extractor (`pdfplumber`) only picks up a merged block on page 1 and misses pages 2 onward, while plain text extraction (`get_text()`) scrambles column order into one flat stream.

To get clean, ordered data without relying on an LLM, the parser reads exact `(x, y)` coordinates of every text line using PyMuPDF and splits each page using the table header's column boundaries.

---

## System Flow

```mermaid
flowchart LR
    A["sci.gov.in/cause-list/ (Live HTML)"] -->|"BeautifulSoup parses glance table"| B["Available Date & PDF Links"]
    B -->|"User clicks a date"| C["FastAPI Backend (/api/extract & /api/pdf)"]
    C -->|"Download once + in-memory cache"| D["SCI Official PDF (api.sci.gov.in)"]
    D -->|"PyMuPDF (x, y) coordinate parser"| E["Structured JSON (SNo sequence, Parties, Advocates, IAs)"]
    D -->|"Inline PDF proxy"| F["Right Pane: Source PDF Viewer"]
    E --> G["Left Pane: Searchable Table / JSON + Download"]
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
| **Live Web Scraping** | `httpx`, BeautifulSoup4 | Fetches live HTML from `sci.gov.in/cause-list/` and maps the 14 `causelist-glance` columns (`rowspan`-aware) |
| **PDF Parsing** | PyMuPDF (`pymupdf`) | Extracts text lines with exact `(x0, y0, x1, y1)` bounding boxes quickly (parses a ~490-page PDF in a few seconds) |
| **Data Models** | Pydantic v2 | Enforces a clean output contract (`CauseListFeed`, `ExtractedCauseList`, `CaseItem`) |
| **Frontend UI** | Vanilla HTML / CSS / JS | Zero build step; single-file split view with search, pagination, JSON toggle, and embedded PDF viewer |
| **Testing** | `pytest` | Verifies HTML table parsing, host allowlist checks, multi-page PDF sequence, and FastAPI routes |

---

## Project Layout

```text
sci_cause_list/
├── app.py              # FastAPI routes + in-memory PDF cache
├── scraper.py          # Live HTML fetcher & URL host allowlist
├── parser.py           # Spatial (x, y) sequential PDF parser
├── models.py           # Pydantic schemas
├── static/
│   └── index.html      # Minimal split-pane UI (Table/JSON + Source PDF)
├── tests/
│   └── test_cause_list.py
├── pyproject.toml
└── run.bat             # Windows shortcut to start server or run tests
```

---

## Setup & Usage (Windows)

```powershell
# 1. Go to the project folder
cd sci_cause_list

# 2. (First time only) Create venv and install dependencies
uv venv .venv
uv pip install --python .venv\Scripts\python.exe -e ".[dev]"

# 3. Start the web app
.\run
```

Open **http://127.0.0.1:8000** in your browser.

To run the test suite:

```powershell
.\run test
```

---

## API Endpoints

- `GET /api/cause-lists` — Fetches live HTML from `https://www.sci.gov.in/cause-list/` and returns all currently listed PDF links by bench/category/date.
- `GET /api/extract?pdf_url=<url>&max_pages=<n>` — Parses the selected PDF into sequential JSON (`max_pages` is optional; omit to parse all pages).
- `GET /api/pdf?pdf_url=<url>` — Streams the official PDF inline so the browser can render it next to the extracted table.

> **Security & Caching Notes:** Only HTTPS URLs on official Supreme Court / S3WaaS hosts (`api.sci.gov.in`, `webapi.sci.gov.in`, `www.sci.gov.in`, `sci.gov.in`, `cdn.s3waas.gov.in`) are accepted. Downloaded PDFs are cached in memory (up to 10 files) so switching page limits or viewing the PDF does not re-download the file; clicking **Refresh Live** clears the cache (`?refresh=true`) to re-fetch updated files cleanly.
