-- PostgreSQL schema for SCI Cause List Scraper & Extractor

CREATE TABLE IF NOT EXISTS cause_lists (
    id              SERIAL PRIMARY KEY,
    pdf_url         TEXT NOT NULL UNIQUE,
    court_number    TEXT,
    bench_category  TEXT,
    sub_category    TEXT,
    list_kind       TEXT,
    date_label      TEXT,
    title           TEXT,
    subtitle        TEXT,
    list_reference  TEXT,
    notice          TEXT,
    total_pages     INTEGER,
    pages_parsed    INTEGER,
    total_items     INTEGER,
    fetched_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS cause_list_items (
    id                          SERIAL PRIMARY KEY,
    cause_list_id               INTEGER NOT NULL REFERENCES cause_lists(id) ON DELETE CASCADE,
    sequence                    INTEGER NOT NULL,
    sno                         TEXT NOT NULL,
    is_connected                BOOLEAN NOT NULL DEFAULT FALSE,
    parent_sno                  TEXT,
    page                        INTEGER NOT NULL,
    court_header                TEXT,
    stage                       TEXT,
    case_number                 TEXT NOT NULL,
    section_code                TEXT,
    petitioner                  TEXT NOT NULL,
    respondent                  TEXT NOT NULL,
    petitioner_advocates        JSONB NOT NULL DEFAULT '[]'::jsonb,
    respondent_advocates        JSONB NOT NULL DEFAULT '[]'::jsonb,
    remarks                     JSONB NOT NULL DEFAULT '[]'::jsonb,
    interlocutory_applications  JSONB NOT NULL DEFAULT '[]'::jsonb,
    UNIQUE (cause_list_id, sequence)
);

CREATE INDEX IF NOT EXISTS idx_cause_list_items_list_seq
    ON cause_list_items (cause_list_id, sequence);

CREATE INDEX IF NOT EXISTS idx_cause_list_items_case_no
    ON cause_list_items (case_number);

CREATE INDEX IF NOT EXISTS idx_cause_list_items_sno
    ON cause_list_items (sno);
