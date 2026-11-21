"""Shared constants, SQLite helpers, v2 universe definitions, and deterministic text cleaning."""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import unicodedata
from pathlib import Path
from typing import Iterable

from bs4 import BeautifulSoup

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCHEMA_PATH = PROJECT_ROOT / "sql" / "schema.sql"
DEFAULT_DB_PATH = PROJECT_ROOT / "data" / "edgar_divergence.db"
DEFAULT_CACHE_DIR = PROJECT_ROOT / ".edgar_cache"
DEFAULT_REPORT_PATH = PROJECT_ROOT / "outputs" / "divergence_report.xlsx"
DEFAULT_CHARTS_DIR = PROJECT_ROOT / "outputs" / "charts"

# v2 Universe: 26 non-financial Dow 30 tickers across 2022-2026.
# Comprises all 25 current non-financial Dow 30 constituents plus INTC (Dow 30 member
# through Nov 2024 when replaced by NVDA).
DOW_26_NON_FINANCIAL_TICKERS: tuple[str, ...] = (
    "AAPL", "AMGN", "AMZN", "BA", "CAT",
    "CRM", "CSCO", "CVX", "DIS", "HD",
    "HON", "IBM", "INTC", "JNJ", "KO",
    "MCD", "MMM", "MRK", "MSFT", "NKE",
    "NVDA", "PG", "SHW", "UNH", "VZ",
    "WMT",
)

# Explicitly excluded Dow 30 Financials / Banks / Insurers / Payment Networks
# due to structurally non-comparable balance-sheet and operating-cash-flow accounting.
EXCLUDED_FINANCIAL_DOW_TICKERS: tuple[str, ...] = ("AXP", "GS", "JPM", "TRV", "V")

DEFAULT_TICKERS: list[str] = list(DOW_26_NON_FINANCIAL_TICKERS)
DEFAULT_START_DATE = "2022-01-01"
DEFAULT_EDGAR_IDENTITY = "AaryanResearch research@example.com"

WORD_RE = re.compile(r"[A-Za-z]{2,}")
HTML_TAG_RE = re.compile(r"<(?:table|div|p|span|tr|td|html|body)\b", re.IGNORECASE)
TOC_LINE_RE = re.compile(r"^\s*(?:table\s+of\s+contents|\d{1,4}|page\s+\d+)\s*$", re.IGNORECASE)
NO_MATERIAL_CHANGE_RE = re.compile(
    r"(?:no\s+material\s+changes?\s+(?:from|to|in)\s+(?:the\s+)?risk\s+factors"
    r"|risk\s+factors\s+(?:previously\s+disclosed|set\s+forth).*?have\s+not\s+materially\s+changed"
    r"|there\s+have\s+been\s+no\s+material\s+changes\s+to\s+our\s+risk\s+factors"
    r"|no\s+significant\s+changes?\s+(?:from|to|in)\s+(?:the\s+)?risk\s+factors"
    r"|none\s+to\s+report"
    r"|not\s+applicable)",
    re.IGNORECASE | re.DOTALL,
)

# Fixed English function stopwords for TF-IDF.
# Explicitly excludes negation terms (no, not, nor, never, without, cannot) and LM lexicon words.
BASE_STOPWORDS: frozenset[str] = frozenset(
    {
        "the", "and", "for", "that", "with", "this", "from", "are", "was", "were",
        "been", "have", "has", "had", "our", "their", "its", "which", "such", "also",
        "into", "than", "other", "these", "those", "there", "where", "when", "while",
        "upon", "about", "after", "before", "during", "through", "between", "under",
        "over", "each", "both", "any", "all", "some", "more", "most", "many", "much",
        "very", "only", "own", "same", "then", "they", "them", "she", "her", "his",
        "him", "who", "whom", "whose", "what", "how", "why", "per", "etc", "including",
        "included", "includes", "related", "primarily", "respectively", "certain",
        "three", "six", "nine", "twelve", "months", "ended", "fiscal", "year", "years",
        "quarter", "quarters", "period", "periods", "december", "september", "june",
        "march", "january", "february", "april", "may", "july", "august", "october",
        "november", "million", "millions", "billion", "billions", "thousand", "thousands",
        "table", "item", "part", "form", "note", "notes", "page", "see", "refer",
        "company", "companies", "inc", "corp", "corporation", "financial", "statements",
        "consolidated", "condensed", "unaudited", "results", "operations",
    }
)


def get_edgar_identity() -> str:
    """Resolve SEC EDGAR User-Agent identity from environment with deterministic fallback."""
    identity = (
        os.environ.get("SEC_EDGAR_IDENTITY")
        or os.environ.get("EDGAR_IDENTITY")
        or DEFAULT_EDGAR_IDENTITY
    ).strip()
    return identity or DEFAULT_EDGAR_IDENTITY


def get_db_connection(db_path: Path | str = DEFAULT_DB_PATH) -> sqlite3.Connection:
    """Open a WAL-mode SQLite connection with foreign keys enforced."""
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def init_db(conn: sqlite3.Connection, schema_path: Path = SCHEMA_PATH) -> None:
    """Apply sql/schema.sql idempotently and migrate v1 -> v2 columns if needed."""
    ddl = schema_path.read_text(encoding="utf-8")
    conn.executescript(ddl)

    # Safe idempotent v1 -> v2 column migrations on existing databases
    existing_cols = {
        r["name"] for r in conn.execute("PRAGMA table_info(divergence_signals)").fetchall()
    }
    migrations = [
        ("avg_total_assets", "REAL"),
        ("accrual_ratio", "REAL"),
        ("winsor_p05_p95_applied", "INTEGER NOT NULL DEFAULT 1"),
    ]
    for col, col_def in migrations:
        if col not in existing_cols:
            conn.execute(f"ALTER TABLE divergence_signals ADD COLUMN {col} {col_def};")
    conn.commit()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_file(path: Path | str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _is_numeric_table_line(line: str) -> bool:
    """Identify tabular financial schedule lines rendered as plain/markdown text."""
    stripped = line.strip()
    if not stripped:
        return False
    if stripped.count("|") >= 2 or re.match(r"^[\-\+\=\|\─\━\│\┌\┐\└\┘\├\┤\┬\┴\┼\s]+$", stripped):
        return True
    non_ws = re.sub(r"\s+", "", stripped)
    if not non_ws:
        return False
    digits = sum(ch.isdigit() for ch in non_ws)
    letters = sum(ch.isalpha() for ch in non_ws)
    if digits >= 4 and (digits / len(non_ws)) > 0.25:
        return True
    if digits >= 6 and letters < digits:
        return True
    return False


def clean_narrative_text(raw_text: str | None) -> str:
    """Deterministically normalize narrative prose and strip embedded numeric tables."""
    if not raw_text:
        return ""

    text = raw_text
    if HTML_TAG_RE.search(text):
        soup = BeautifulSoup(text, "lxml")
        for tag in soup(["script", "style"]):
            tag.decompose()
        for table in soup.find_all("table"):
            table_txt = table.get_text(" ", strip=True)
            non_ws = re.sub(r"\s+", "", table_txt)
            if non_ws:
                digit_ratio = sum(ch.isdigit() for ch in non_ws) / len(non_ws)
                if digit_ratio > 0.15 or "$" in non_ws:
                    table.decompose()
        text = soup.get_text("\n")

    text = unicodedata.normalize("NFKC", text)
    text = (
        text.replace("\u2019", "'")
        .replace("\u2018", "'")
        .replace("\u201c", '"')
        .replace("\u201d", '"')
        .replace("\u2014", " - ")
        .replace("\u2013", " - ")
        .replace("\u00a0", " ")
    )

    cleaned_lines: list[str] = []
    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        if TOC_LINE_RE.match(s):
            continue
        if _is_numeric_table_line(s):
            continue
        cleaned_lines.append(s)

    joined = "\n".join(cleaned_lines)
    joined = re.sub(r"[ \t]+", " ", joined)
    return joined.strip()


def tokenize_words(clean_text: str) -> list[str]:
    """Extract deterministic alphabetic word tokens (length >= 2, no stemming)."""
    if not clean_text:
        return []
    return WORD_RE.findall(clean_text)


def classify_section_status(
    section_type: str,
    form_type: str,
    clean_text: str,
    word_count: int,
) -> str:
    """Classify section completeness and detect 10-Q Risk Factor no-change boilerplate."""
    if word_count == 0 or not clean_text:
        return "MISSING"
    if section_type == "RISK_FACTORS" and form_type.startswith("10-Q"):
        if word_count < 150:
            return "NO_MATERIAL_CHANGE"
        if word_count < 400 and NO_MATERIAL_CHANGE_RE.search(clean_text):
            return "NO_MATERIAL_CHANGE"
    if word_count < 250:
        return "TOO_SHORT"
    return "OK"


def build_tfidf_stopwords(lm_protected_words: Iterable[str]) -> frozenset[str]:
    """Return fixed stopword set guaranteed never to drop Loughran-McDonald lexicon terms."""
    protected = {w.lower() for w in lm_protected_words}
    return frozenset(w for w in BASE_STOPWORDS if w not in protected)
