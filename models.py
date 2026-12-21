"""Pydantic data models for the SCI Cause List live fetcher and PDF parser."""

from pydantic import BaseModel, Field


class CauseListLink(BaseModel):
    """One clickable date entry from the SCI 'Cause List' / Glance table."""

    court_number: str
    bench_category: str  # e.g. JUDGE, CHAMBER, SINGLE JUDGE, REVIEW & CURATIVE, REGISTRAR, WEEKLY
    sub_category: str    # e.g. MISCELLANEOUS, REGULAR, GENERAL
    list_kind: str       # e.g. ADVANCE, MAIN, SUPPL.
    date_label: str      # e.g. 04-01-2027
    pdf_url: str


class CauseListFeed(BaseModel):
    """Live index fetched from https://www.sci.gov.in/cause-list/."""

    source_url: str
    fetched_at: str
    total_links: int
    links: list[CauseListLink] = Field(default_factory=list)


class CaseItem(BaseModel):
    """One sequentially listed matter extracted from a Cause List PDF."""

    sequence: int
    sno: str
    is_connected: bool = False
    parent_sno: str | None = None
    page: int
    court_header: str | None = None
    stage: str | None = None
    case_number: str
    section_code: str | None = None
    petitioner: str
    respondent: str
    petitioner_advocates: list[str] = Field(default_factory=list)
    respondent_advocates: list[str] = Field(default_factory=list)
    remarks: list[str] = Field(default_factory=list)
    interlocutory_applications: list[str] = Field(default_factory=list)


class ExtractedCauseList(BaseModel):
    """Full structured output for one Cause List PDF."""

    pdf_url: str
    title: str | None = None
    subtitle: str | None = None
    list_reference: str | None = None
    notice: str | None = None
    total_pages: int
    pages_parsed: int
    total_items: int
    updated_at: str | None = None
    pdf_sha256: str | None = None
    items: list[CaseItem] = Field(default_factory=list)
