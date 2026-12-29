"""SQLite persistent storage with WAL mode, 3-day recurring lifecycle, and atomic exports."""

from __future__ import annotations

import csv
import json
import os
import re
import sqlite3
import threading
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator, Optional, Sequence

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from shared.models import JobOffer, JobStatus, RunStats
from shared.text import canonicalize_company_name, extract_candidate_domains, extract_root_domain, norm

TRACKER_COLUMNS = (
    "status",
    "match_score",
    "company",
    "title",
    "contract_type",
    "location",
    "language",
    "posted_date",
    "easy_apply",
    "years_required",
    "required_languages",
    "language_levels",
    "match_reason",
    "letter_path",
    "url",
    "job_id",
    "source",
    "fetched_at",
    "content_hash",
    "description",
    "last_seen_at",
    "times_seen",
    "evaluated_at",
    "duplicate_of",
    "tier",
    "recommendation",
    "pre_score",
    "work_mode",
    "missing_keywords",
    "filter_reason",
)

_COLUMN_WIDTHS = {
    "status": 14,
    "match_score": 13,
    "tier": 7,
    "recommendation": 20,
    "pre_score": 11,
    "company": 24,
    "title": 38,
    "contract_type": 14,
    "location": 24,
    "work_mode": 14,
    "language": 10,
    "posted_date": 14,
    "easy_apply": 12,
    "years_required": 22,
    "required_languages": 22,
    "language_levels": 38,
    "missing_keywords": 32,
    "match_reason": 52,
    "filter_reason": 42,
    "letter_path": 40,
    "url": 46,
    "job_id": 22,
    "source": 18,
    "fetched_at": 22,
    "content_hash": 20,
    "description": 60,
    "last_seen_at": 22,
    "times_seen": 12,
    "evaluated_at": 22,
    "duplicate_of": 46,
}

_MIGRATION_COLUMN_DEFS: tuple[tuple[str, str], ...] = (
    ("easy_apply", "TEXT NOT NULL DEFAULT ''"),
    ("years_required", "TEXT NOT NULL DEFAULT ''"),
    ("required_languages", "TEXT NOT NULL DEFAULT ''"),
    ("language_levels", "TEXT NOT NULL DEFAULT ''"),
    ("last_seen_at", "TEXT NOT NULL DEFAULT ''"),
    ("times_seen", "INTEGER NOT NULL DEFAULT 1"),
    ("updated_at", "TEXT NOT NULL DEFAULT ''"),
    ("evaluated_at", "TEXT NOT NULL DEFAULT ''"),
    ("duplicate_of", "TEXT NOT NULL DEFAULT ''"),
)

_STATUS_FILLS = {
    JobStatus.DRAFTED.value: PatternFill("solid", fgColor="D9EAD3"),
    JobStatus.SHORTLISTED.value: PatternFill("solid", fgColor="CFE2F3"),
    JobStatus.APPLIED.value: PatternFill("solid", fgColor="B6D7A8"),
    JobStatus.SCORED.value: PatternFill("solid", fgColor="D9E1F2"),
    JobStatus.CLEANED.value: PatternFill("solid", fgColor="E2EFDA"),
    JobStatus.NEW.value: PatternFill("solid", fgColor="FFF2CC"),
    JobStatus.FILTERED_OUT.value: PatternFill("solid", fgColor="FCE4D6"),
    JobStatus.DUPLICATE.value: PatternFill("solid", fgColor="E6E6E6"),
    JobStatus.REJECTED.value: PatternFill("solid", fgColor="F4CCCC"),
}

_ISO_DATE_PREFIX_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _parse_iso_date(raw: str) -> Optional[datetime]:
    m = _ISO_DATE_PREFIX_RE.match((raw or "").strip())
    if not m:
        return None
    try:
        return datetime.strptime(m.group(1), "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _parse_iso_datetime(raw: str) -> Optional[datetime]:
    txt = (raw or "").strip()
    if not txt:
        return None
    if txt.endswith("Z"):
        txt = txt[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(txt)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return _parse_iso_date(raw)


def _norm_company_key(company: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", norm(company or "")).strip()


def _norm_email_key(email: str) -> str:
    return (email or "").strip().lower()


def _atomic_replace(tmp_path: Path, target_path: Path, pending_path: Path) -> Path:
    """Atomically move `tmp_path` onto `target_path`, falling back to `pending_path` on Windows lock."""
    try:
        os.replace(str(tmp_path), str(target_path))
        return target_path
    except PermissionError:
        print(
            f"[warn] '{target_path}' is currently locked (e.g. open in Excel). "
            f"Saved latest export to '{pending_path}' instead."
        )
        os.replace(str(tmp_path), str(pending_path))
        return pending_path


class JobStorage:
    """SQLite storage manager with WAL durability, lifecycle tracking, and atomic exports."""

    def __init__(self, db_path: str | Path = "jobs.db") -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._db_lock = threading.RLock()
        self._session_conn: Optional[sqlite3.Connection] = None
        self._in_batch = False
        self._init_db()

    @contextmanager
    def session(self) -> Iterator[JobStorage]:
        """Keep one WAL SQLite connection open for fast repeated/batched operations."""
        with self._db_lock:
            if self._session_conn is not None:
                yield self
                return
            conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout = 5000")
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = NORMAL")
            conn.execute("PRAGMA temp_store = MEMORY")
            conn.execute("PRAGMA cache_size = -16000")
            self._session_conn = conn
            self._in_batch = False
        try:
            yield self
        finally:
            with self._db_lock:
                self._in_batch = False
                to_close = self._session_conn
                self._session_conn = None
                if to_close is not None:
                    try:
                        to_close.commit()
                    except Exception:
                        pass
                    to_close.close()

    @contextmanager
    def batch_transaction(self) -> Iterator[None]:
        """Coalesce multiple writes into a single SQLite commit inside an active session."""
        with self._db_lock:
            if self._session_conn is None or self._in_batch:
                yield
                return
            self._in_batch = True
            try:
                yield
                self._session_conn.commit()
            except Exception:
                self._session_conn.rollback()
                raise
            finally:
                self._in_batch = False

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        """Yield a SQLite connection (reusing session conn when active, else deterministic close)."""
        with self._db_lock:
            if self._session_conn is not None:
                conn = self._session_conn
                if self._in_batch:
                    yield conn
                else:
                    try:
                        yield conn
                        conn.commit()
                    except Exception:
                        conn.rollback()
                        raise
                return
        with closing(sqlite3.connect(str(self.db_path))) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout = 5000")
            with conn:
                yield conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS jobs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_id TEXT NOT NULL DEFAULT '',
                    source TEXT NOT NULL DEFAULT '',
                    title TEXT NOT NULL DEFAULT '',
                    company TEXT NOT NULL DEFAULT '',
                    location TEXT NOT NULL DEFAULT '',
                    contract_type TEXT NOT NULL DEFAULT '',
                    posted_date TEXT NOT NULL DEFAULT '',
                    url TEXT NOT NULL UNIQUE,
                    description TEXT NOT NULL DEFAULT '',
                    language TEXT NOT NULL DEFAULT '',
                    fetched_at TEXT NOT NULL DEFAULT '',
                    content_hash TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'NEW',
                    match_score INTEGER,
                    match_reason TEXT NOT NULL DEFAULT '',
                    letter_path TEXT NOT NULL DEFAULT '',
                    easy_apply TEXT NOT NULL DEFAULT '',
                    years_required TEXT NOT NULL DEFAULT '',
                    required_languages TEXT NOT NULL DEFAULT '',
                    language_levels TEXT NOT NULL DEFAULT '',
                    dedup_reason TEXT NOT NULL DEFAULT '',
                    last_seen_at TEXT NOT NULL DEFAULT '',
                    times_seen INTEGER NOT NULL DEFAULT 1,
                    updated_at TEXT NOT NULL DEFAULT '',
                    evaluated_at TEXT NOT NULL DEFAULT '',
                    duplicate_of TEXT NOT NULL DEFAULT ''
                )
                """
            )
            # Safe idempotent migration for pre-existing jobs.db files.
            existing_cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(jobs)").fetchall()
            }
            for col_name, col_def in _MIGRATION_COLUMN_DEFS:
                if col_name not in existing_cols:
                    conn.execute(f"ALTER TABLE jobs ADD COLUMN {col_name} {col_def}")

            # Backfill legacy rows once.
            conn.execute("UPDATE jobs SET last_seen_at = fetched_at WHERE last_seen_at = ''")
            conn.execute("UPDATE jobs SET updated_at = fetched_at WHERE updated_at = ''")

            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_at TEXT NOT NULL,
                    source TEXT NOT NULL,
                    fetched INTEGER NOT NULL DEFAULT 0,
                    new_count INTEGER NOT NULL DEFAULT 0,
                    duplicate_count INTEGER NOT NULL DEFAULT 0,
                    shortlisted_count INTEGER NOT NULL DEFAULT 0,
                    drafted_count INTEGER NOT NULL DEFAULT 0,
                    notes TEXT NOT NULL DEFAULT ''
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_company ON jobs(company)")
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_jobs_source_status ON jobs(source, status)"
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_last_seen ON jobs(last_seen_at)")

            # Durable URL outcome cache (avoids re-fetching FILTERED / 404 detail pages across runs).
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS url_cache (
                    url TEXT PRIMARY KEY,
                    source TEXT NOT NULL DEFAULT '',
                    outcome TEXT NOT NULL,
                    reason TEXT NOT NULL DEFAULT '',
                    checked_at TEXT NOT NULL,
                    hits INTEGER NOT NULL DEFAULT 1
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_url_cache_outcome_ts ON url_cache(outcome, checked_at)"
            )

            # Resumable scrape sessions, completed work units, and durable candidate frontier queue.
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS scrape_sessions (
                    session_id TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    sources_json TEXT NOT NULL,
                    options_json TEXT NOT NULL DEFAULT '{}',
                    pause_reason TEXT NOT NULL DEFAULT ''
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS checkpoint_units (
                    session_id TEXT NOT NULL,
                    source TEXT NOT NULL,
                    unit_key TEXT NOT NULL,
                    completed_at TEXT NOT NULL,
                    PRIMARY KEY (session_id, source, unit_key)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS pending_candidates (
                    session_id TEXT NOT NULL,
                    source TEXT NOT NULL,
                    url TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'PENDING',
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (session_id, source, url)
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_pending_lookup ON pending_candidates(session_id, source, status)"
            )

            # Layer 2: durable cleaning decisions & structured CV-match evaluations.
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS job_cleaning (
                    url TEXT PRIMARY KEY,
                    gate_version TEXT NOT NULL DEFAULT '',
                    decision TEXT NOT NULL DEFAULT '',
                    category TEXT NOT NULL DEFAULT '',
                    reason TEXT NOT NULL DEFAULT '',
                    work_mode TEXT NOT NULL DEFAULT '',
                    language_summary TEXT NOT NULL DEFAULT '',
                    min_years INTEGER,
                    max_years INTEGER,
                    cleaned_at TEXT NOT NULL DEFAULT ''
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_job_cleaning_decision ON job_cleaning(decision, category)"
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS job_evaluations (
                    url TEXT PRIMARY KEY,
                    profile_version TEXT NOT NULL DEFAULT '',
                    scoring_version TEXT NOT NULL DEFAULT '',
                    stage TEXT NOT NULL DEFAULT '',
                    pre_score INTEGER,
                    final_score INTEGER,
                    tier TEXT NOT NULL DEFAULT '',
                    recommendation TEXT NOT NULL DEFAULT '',
                    confidence REAL,
                    subscores_json TEXT NOT NULL DEFAULT '{}',
                    strengths_json TEXT NOT NULL DEFAULT '[]',
                    gaps_json TEXT NOT NULL DEFAULT '[]',
                    missing_keywords_json TEXT NOT NULL DEFAULT '[]',
                    evidence_json TEXT NOT NULL DEFAULT '[]',
                    caps_json TEXT NOT NULL DEFAULT '[]',
                    model TEXT NOT NULL DEFAULT '',
                    evaluated_at TEXT NOT NULL DEFAULT ''
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_job_eval_tier_score ON job_evaluations(tier, final_score DESC)"
            )

            # Agentic layer: generated artifacts audit trail (motivation letters, future tailored CVs).
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS agent_artifacts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_url TEXT NOT NULL,
                    artifact_type TEXT NOT NULL,
                    file_path TEXT NOT NULL,
                    language TEXT NOT NULL DEFAULT '',
                    provider TEXT NOT NULL DEFAULT '',
                    model TEXT NOT NULL DEFAULT '',
                    word_count INTEGER NOT NULL DEFAULT 0,
                    estimated_pages INTEGER NOT NULL DEFAULT 1,
                    revisions INTEGER NOT NULL DEFAULT 0,
                    grounding_warnings_json TEXT NOT NULL DEFAULT '[]',
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_agent_artifacts_url_type ON agent_artifacts(job_url, artifact_type)"
            )

            # Proactive outreach ledger: strict dedup/cooldown tracking for drafted emails.
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS outreach_ledger (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    company TEXT NOT NULL,
                    company_norm TEXT NOT NULL,
                    recipient_email TEXT NOT NULL,
                    email_norm TEXT NOT NULL,
                    target_role TEXT NOT NULL DEFAULT '',
                    source_url TEXT NOT NULL DEFAULT '',
                    hook TEXT NOT NULL DEFAULT '',
                    subject TEXT NOT NULL DEFAULT '',
                    body TEXT NOT NULL DEFAULT '',
                    language TEXT NOT NULL DEFAULT '',
                    provider TEXT NOT NULL DEFAULT '',
                    account_alias TEXT NOT NULL DEFAULT '',
                    draft_ref TEXT NOT NULL DEFAULT '',
                    word_count INTEGER NOT NULL DEFAULT 0,
                    drafted_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_outreach_company_ts ON outreach_ledger(company_norm, drafted_at DESC)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_outreach_email_ts ON outreach_ledger(email_norm, drafted_at DESC)"
            )
            ledger_cols = {
                r["name"] for r in conn.execute("PRAGMA table_info(outreach_ledger)").fetchall()
            }
            if "body" not in ledger_cols:
                conn.execute("ALTER TABLE outreach_ledger ADD COLUMN body TEXT NOT NULL DEFAULT ''")

            # Persistent company deduplication ledger (never repeat previously discovered/drafted/sent/skipped companies).
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS seen_companies (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    canonical_name TEXT NOT NULL DEFAULT '',
                    root_domain TEXT NOT NULL DEFAULT '',
                    extra_domains_json TEXT NOT NULL DEFAULT '[]',
                    company TEXT NOT NULL DEFAULT '',
                    target_role TEXT NOT NULL DEFAULT '',
                    source_url TEXT NOT NULL DEFAULT '',
                    first_seen_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'discovered'
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_seen_companies_canonical ON seen_companies(canonical_name)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_seen_companies_domain ON seen_companies(root_domain)"
            )
            self._backfill_seen_companies_conn(conn)

    @staticmethod
    def _row_to_job(row: sqlite3.Row) -> JobOffer:
        keys = set(row.keys())
        return JobOffer(
            job_id=row["job_id"] or "",
            source=row["source"] or "",
            title=row["title"] or "",
            company=row["company"] or "",
            location=row["location"] or "",
            contract_type=row["contract_type"] or "",
            posted_date=row["posted_date"] or "",
            url=row["url"] or "",
            description=row["description"] or "",
            language=row["language"] or "",
            fetched_at=row["fetched_at"] or "",
            content_hash=row["content_hash"] or "",
            status=row["status"] or JobStatus.NEW.value,
            match_score=row["match_score"],
            match_reason=row["match_reason"] or "",
            letter_path=row["letter_path"] or "",
            easy_apply=(row["easy_apply"] or "") if "easy_apply" in keys else "",
            years_required=(row["years_required"] or "") if "years_required" in keys else "",
            required_languages=(row["required_languages"] or "") if "required_languages" in keys else "",
            language_levels=(row["language_levels"] or "") if "language_levels" in keys else "",
            last_seen_at=(row["last_seen_at"] or "") if "last_seen_at" in keys else "",
            times_seen=int(row["times_seen"] or 1) if "times_seen" in keys else 1,
            updated_at=(row["updated_at"] or "") if "updated_at" in keys else "",
            evaluated_at=(row["evaluated_at"] or "") if "evaluated_at" in keys else "",
            duplicate_of=(row["duplicate_of"] or "") if "duplicate_of" in keys else "",
        )

    def get_all_jobs(self) -> list[JobOffer]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM jobs
                ORDER BY
                    CASE status
                        WHEN 'SHORTLISTED' THEN 1
                        WHEN 'DRAFTED' THEN 2
                        WHEN 'APPLIED' THEN 3
                        WHEN 'SCORED' THEN 4
                        WHEN 'CLEANED' THEN 5
                        WHEN 'NEW' THEN 6
                        WHEN 'FILTERED_OUT' THEN 7
                        WHEN 'REJECTED' THEN 8
                        WHEN 'DUPLICATE' THEN 9
                        ELSE 10
                    END,
                    COALESCE(match_score, -1) DESC,
                    fetched_at DESC,
                    id DESC
                """
            ).fetchall()
        return [self._row_to_job(r) for r in rows]

    def get_jobs_by_status(self, status: str) -> list[JobOffer]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM jobs WHERE status = ? ORDER BY COALESCE(match_score, -1) DESC, id DESC",
                (status,),
            ).fetchall()
        return [self._row_to_job(r) for r in rows]

    def get_status_counts(self) -> dict[str, int]:
        """Return `{status: count}` summary across all stored rows."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT status, COUNT(*) AS cnt FROM jobs GROUP BY status"
            ).fetchall()
        return {str(r["status"]): int(r["cnt"]) for r in rows}

    def insert_job(
        self,
        job: JobOffer,
        dedup_reason: Optional[str] = None,
        duplicate_of: str = "",
    ) -> bool:
        """Insert a job offer. Returns True if inserted, False if canonical URL already exists."""
        now_iso = job.fetched_at or _utc_now_iso()
        last_seen = job.last_seen_at or now_iso
        updated = job.updated_at or now_iso
        times_seen = max(1, int(job.times_seen or 1))
        dup_target = duplicate_of or job.duplicate_of or ""

        with self._connect() as conn:
            cursor = conn.execute(
                """
                INSERT OR IGNORE INTO jobs (
                    job_id, source, title, company, location, contract_type,
                    posted_date, url, description, language, fetched_at,
                    content_hash, status, match_score, match_reason, letter_path,
                    easy_apply, years_required, required_languages, language_levels,
                    dedup_reason, last_seen_at, times_seen, updated_at,
                    evaluated_at, duplicate_of
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job.job_id,
                    job.source,
                    job.title,
                    job.company,
                    job.location,
                    job.contract_type,
                    job.posted_date,
                    job.url,
                    job.description,
                    job.language,
                    job.fetched_at or now_iso,
                    job.content_hash,
                    job.status,
                    job.match_score,
                    job.match_reason,
                    job.letter_path,
                    job.easy_apply,
                    job.years_required,
                    job.required_languages,
                    job.language_levels,
                    dedup_reason or "",
                    last_seen,
                    times_seen,
                    updated,
                    job.evaluated_at,
                    dup_target,
                ),
            )
            return cursor.rowcount > 0

    def touch_seen(self, url: str, seen_at: Optional[str] = None) -> bool:
        """Record that an existing job URL was re-observed without modifying its status."""
        if not url:
            return False
        ts = seen_at or _utc_now_iso()
        with self._connect() as conn:
            cursor = conn.execute(
                """
                UPDATE jobs
                SET last_seen_at = ?,
                    updated_at = ?,
                    times_seen = COALESCE(times_seen, 1) + 1
                WHERE url = ?
                """,
                (ts, ts, url),
            )
            return cursor.rowcount > 0

    def update_score(self, url: str, score: int, reason: str, status: str) -> None:
        now_iso = _utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE jobs
                SET match_score = ?,
                    match_reason = ?,
                    status = ?,
                    evaluated_at = ?,
                    updated_at = ?
                WHERE url = ?
                """,
                (int(score), reason, status, now_iso, now_iso, url),
            )

    def update_letter(
        self, url: str, letter_path: str, status: str = JobStatus.DRAFTED.value
    ) -> None:
        now_iso = _utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE jobs
                SET letter_path = ?,
                    status = ?,
                    updated_at = ?
                WHERE url = ?
                """,
                (str(letter_path), status, now_iso, url),
            )

    def find_job(
        self, url: str = "", job_id: str = "", db_id: Optional[int] = None
    ) -> Optional[JobOffer]:
        """Find an existing job by SQLite row id, canonical URL, or exact/prefix job_id."""
        with self._connect() as conn:
            if db_id is not None:
                row = conn.execute("SELECT * FROM jobs WHERE id = ?", (int(db_id),)).fetchone()
                if row is not None:
                    return self._row_to_job(row)
            if url:
                row = conn.execute("SELECT * FROM jobs WHERE url = ?", (url,)).fetchone()
                if row is not None:
                    return self._row_to_job(row)
            if job_id:
                row = conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
                if row is not None:
                    return self._row_to_job(row)
                row = conn.execute(
                    "SELECT * FROM jobs WHERE job_id LIKE ? ORDER BY id DESC LIMIT 1",
                    (f"{job_id}%",),
                ).fetchone()
                if row is not None:
                    return self._row_to_job(row)
        return None

    def update_job_enrichment(
        self,
        url: str,
        description: str,
        language: str,
        content_hash: str,
        title: str = "",
        company: str = "",
        location: str = "",
        contract_type: str = "",
        posted_date: str = "",
        easy_apply: str = "",
        years_required: str = "",
        required_languages: str = "",
        language_levels: str = "",
        overwrite_metadata: bool = False,
        reset_filtered_status: bool = False,
    ) -> None:
        """Update description, language, content_hash, extracted metadata, and base fields.

        When overwrite_metadata=False (default), only blank base fields are filled.
        When overwrite_metadata=True, non-empty incoming values replace existing base fields.
        When reset_filtered_status=True, rows currently in FILTERED_OUT are reset to NEW
        and their stale FILTERED_OUT job_cleaning entry is removed so Layer 2a re-evaluates them.
        """
        overwrite = 1 if overwrite_metadata else 0
        reset_filtered = 1 if reset_filtered_status else 0
        now_iso = _utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE jobs
                SET description = ?,
                    language = ?,
                    content_hash = ?,
                    title = CASE WHEN ? != '' AND (? = 1 OR TRIM(title) = '') THEN ? ELSE title END,
                    company = CASE WHEN ? != '' AND (? = 1 OR TRIM(company) = '') THEN ? ELSE company END,
                    location = CASE WHEN ? != '' AND (? = 1 OR TRIM(location) = '') THEN ? ELSE location END,
                    contract_type = CASE WHEN ? != '' AND (? = 1 OR TRIM(contract_type) = '') THEN ? ELSE contract_type END,
                    posted_date = CASE WHEN ? != '' AND (? = 1 OR TRIM(posted_date) = '') THEN ? ELSE posted_date END,
                    easy_apply = CASE WHEN ? != '' THEN ? ELSE easy_apply END,
                    years_required = CASE WHEN ? != '' THEN ? ELSE years_required END,
                    required_languages = CASE WHEN ? != '' THEN ? ELSE required_languages END,
                    language_levels = CASE WHEN ? != '' THEN ? ELSE language_levels END,
                    status = CASE WHEN ? = 1 AND status = 'FILTERED_OUT' THEN 'NEW' ELSE status END,
                    last_seen_at = ?,
                    updated_at = ?
                WHERE url = ?
                """,
                (
                    description,
                    language,
                    content_hash,
                    title, overwrite, title,
                    company, overwrite, company,
                    location, overwrite, location,
                    contract_type, overwrite, contract_type,
                    posted_date, overwrite, posted_date,
                    easy_apply, easy_apply,
                    years_required, years_required,
                    required_languages, required_languages,
                    language_levels, language_levels,
                    reset_filtered,
                    now_iso,
                    now_iso,
                    url,
                ),
            )
            if reset_filtered_status:
                conn.execute(
                    "DELETE FROM job_cleaning WHERE url = ? AND decision = 'FILTERED_OUT'",
                    (url,),
                )

    def mark_duplicate(
        self,
        url: str,
        dedup_reason: str,
        duplicate_of: str = "",
    ) -> None:
        """Mark an existing row as DUPLICATE with audit reason and canonical target URL."""
        now_iso = _utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE jobs
                SET status = ?,
                    dedup_reason = ?,
                    duplicate_of = ?,
                    updated_at = ?
                WHERE url = ?
                """,
                (JobStatus.DUPLICATE.value, dedup_reason, duplicate_of, now_iso, url),
            )

    @staticmethod
    def reset_database(
        db_path: str | Path,
        *,
        excel_path: Optional[str | Path] = None,
        csv_path: Optional[str | Path] = None,
        backup_dir: Optional[str | Path] = "output/backups",
    ) -> Optional[Path]:
        """Back up an existing SQLite DB (WAL-safe) and remove DB + tracker files for a fresh start."""
        db = Path(db_path)
        backup_path: Optional[Path] = None

        if db.exists() and backup_dir is not None:
            b_dir = Path(backup_dir)
            b_dir.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
            backup_path = b_dir / f"{db.stem}_{stamp}.db"
            with closing(sqlite3.connect(str(db))) as src, closing(
                sqlite3.connect(str(backup_path))
            ) as dst:
                src.backup(dst)

        for target in (db, Path(f"{db}-wal"), Path(f"{db}-shm")):
            target.unlink(missing_ok=True)

        for export_file in (excel_path, csv_path):
            if not export_file:
                continue
            p = Path(export_file)
            if not p.exists():
                continue
            try:
                p.unlink()
            except PermissionError:
                print(
                    f"[warn] Could not remove '{p}' because it is currently open/locked. "
                    "Close it before exporting to avoid a .pending file."
                )

        return backup_path

    def log_run(self, stats: RunStats, source: str) -> None:
        run_at = _utc_now_iso()
        notes = stats.stopped_reason or ""
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO runs (
                    run_at, source, fetched, new_count, duplicate_count,
                    shortlisted_count, drafted_count, notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_at,
                    source,
                    stats.fetched,
                    stats.new,
                    stats.total_duplicates,
                    stats.shortlisted,
                    stats.drafted,
                    notes,
                ),
            )

    def export_tracker(
        self,
        excel_path: str | Path = "jobs_tracker.xlsx",
        csv_path: Optional[str | Path] = "jobs_tracker.csv",
    ) -> tuple[Path, Optional[Path]]:
        """Atomically export stored jobs to Excel (.xlsx) and optional UTF-8-SIG CSV."""
        jobs = self.get_all_jobs()
        evals = self.get_all_evaluations()
        cleanings = self.get_all_cleaning_records()
        xlsx = Path(excel_path)
        xlsx.parent.mkdir(parents=True, exist_ok=True)
        tmp_xlsx = xlsx.parent / f".{xlsx.stem}.tmp.xlsx"
        pending_xlsx = xlsx.parent / f"{xlsx.stem}.pending.xlsx"

        wb = Workbook()
        ws = wb.active
        ws.title = "Jobs Tracker"

        header_font = Font(bold=True, color="FFFFFF", size=11)
        header_fill = PatternFill("solid", fgColor="1F4E78")
        header_align = Alignment(horizontal="left", vertical="center", wrap_text=True)

        ws.append(list(TRACKER_COLUMNS))
        for col_idx, col_name in enumerate(TRACKER_COLUMNS, start=1):
            cell = ws.cell(row=1, column=col_idx)
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = header_align
            ws.column_dimensions[get_column_letter(col_idx)].width = _COLUMN_WIDTHS.get(
                col_name, 20
            )
        ws.row_dimensions[1].height = 24

        link_font = Font(color="0563C1", underline="single")
        body_align = Alignment(horizontal="left", vertical="top", wrap_text=True)

        for row_idx, job in enumerate(jobs, start=2):
            data = self._merge_export_row(job, evals.get(job.url), cleanings.get(job.url))
            row_values = []
            for col in TRACKER_COLUMNS:
                val = data.get(col, "")
                if col == "description" and isinstance(val, str) and len(val) > 32000:
                    val = val[:32000] + "\n...[truncated for Excel cell limit]"
                row_values.append(val)
            ws.append(row_values)

            status_fill = _STATUS_FILLS.get(job.status)
            for col_idx, col_name in enumerate(TRACKER_COLUMNS, start=1):
                cell = ws.cell(row=row_idx, column=col_idx)
                cell.alignment = body_align
                if col_name == "status" and status_fill is not None:
                    cell.fill = status_fill
                elif col_name == "url" and isinstance(cell.value, str) and cell.value.startswith("http"):
                    cell.hyperlink = cell.value
                    cell.font = link_font

            ws.row_dimensions[row_idx].height = 42

        ws.freeze_panes = "A2"
        last_col = get_column_letter(len(TRACKER_COLUMNS))
        ws.auto_filter.ref = f"A1:{last_col}{max(len(jobs) + 1, 1)}"

        try:
            wb.save(str(tmp_xlsx))
            saved_xlsx = _atomic_replace(tmp_xlsx, xlsx, pending_xlsx)
        except Exception:
            if tmp_xlsx.exists():
                tmp_xlsx.unlink(missing_ok=True)
            raise

        saved_csv: Optional[Path] = None
        if csv_path:
            csv_target = Path(csv_path)
            csv_target.parent.mkdir(parents=True, exist_ok=True)
            tmp_csv = csv_target.parent / f".{csv_target.stem}.tmp.csv"
            pending_csv = csv_target.parent / f"{csv_target.stem}.pending.csv"
            try:
                with tmp_csv.open("w", encoding="utf-8-sig", newline="") as fh:
                    writer = csv.DictWriter(fh, fieldnames=list(TRACKER_COLUMNS))
                    writer.writeheader()
                    for job in jobs:
                        data = self._merge_export_row(job, evals.get(job.url), cleanings.get(job.url))
                        writer.writerow({col: data.get(col, "") for col in TRACKER_COLUMNS})
                saved_csv = _atomic_replace(tmp_csv, csv_target, pending_csv)
            except Exception:
                if tmp_csv.exists():
                    tmp_csv.unlink(missing_ok=True)
                raise

        return saved_xlsx, saved_csv

    # ------------------------------------------------------------------
    # URL outcome cache (persistent across runs)
    # ------------------------------------------------------------------

    def record_url_outcome(
        self,
        url: str,
        source: str,
        outcome: str,
        reason: str = "",
        checked_at: Optional[str] = None,
    ) -> None:
        """Record the outcome ('SAVED', 'FILTERED', 'NOT_FOUND', 'ERROR') of checking a URL."""
        if not url:
            return
        ts = checked_at or _utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO url_cache (url, source, outcome, reason, checked_at, hits)
                VALUES (?, ?, ?, ?, ?, 1)
                ON CONFLICT(url) DO UPDATE SET
                    source = excluded.source,
                    outcome = excluded.outcome,
                    reason = excluded.reason,
                    checked_at = excluded.checked_at,
                    hits = url_cache.hits + 1
                """,
                (url, source, outcome, (reason or "")[:300], ts),
            )

    def get_cached_skip_urls(
        self,
        ttl_days: int = 14,
        *,
        now: Optional[datetime] = None,
    ) -> set[str]:
        """Return URLs with FILTERED/NOT_FOUND outcome still inside ttl_days."""
        if ttl_days <= 0:
            return set()
        ref = now or datetime.now(timezone.utc)
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT url, checked_at FROM url_cache WHERE outcome IN ('FILTERED', 'NOT_FOUND')"
            ).fetchall()
        skip: set[str] = set()
        for row in rows:
            dt = _parse_iso_date(str(row["checked_at"] or ""))
            if dt is None:
                continue
            if (ref.date() - dt.date()).days < ttl_days:
                skip.add(str(row["url"]))
        return skip

    def get_url_cache_counts(self) -> dict[str, int]:
        """Return `{outcome: count}` across all rows in url_cache."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT outcome, COUNT(*) AS cnt FROM url_cache GROUP BY outcome"
            ).fetchall()
        return {str(r["outcome"]): int(r["cnt"]) for r in rows}

    # ------------------------------------------------------------------
    # Resumable scrape sessions, checkpoint units & frontier queue
    # ------------------------------------------------------------------

    def create_scrape_session(
        self,
        session_id: str,
        sources: list[str],
        options: Optional[dict[str, Any]] = None,
    ) -> str:
        ts = _utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO scrape_sessions (
                    session_id, status, started_at, updated_at,
                    sources_json, options_json, pause_reason
                ) VALUES (?, 'RUNNING', ?, ?, ?, ?, '')
                """,
                (
                    session_id,
                    ts,
                    ts,
                    json.dumps(list(sources)),
                    json.dumps(options or {}),
                ),
            )
        return session_id

    def update_scrape_session(
        self,
        session_id: str,
        *,
        status: Optional[str] = None,
        pause_reason: Optional[str] = None,
    ) -> None:
        ts = _utc_now_iso()
        with self._connect() as conn:
            if status is not None and pause_reason is not None:
                conn.execute(
                    "UPDATE scrape_sessions SET status = ?, pause_reason = ?, updated_at = ? WHERE session_id = ?",
                    (status, pause_reason, ts, session_id),
                )
            elif status is not None:
                conn.execute(
                    "UPDATE scrape_sessions SET status = ?, updated_at = ? WHERE session_id = ?",
                    (status, ts, session_id),
                )
            elif pause_reason is not None:
                conn.execute(
                    "UPDATE scrape_sessions SET pause_reason = ?, updated_at = ? WHERE session_id = ?",
                    (pause_reason, ts, session_id),
                )

    @staticmethod
    def _row_to_session(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "session_id": str(row["session_id"]),
            "status": str(row["status"]),
            "started_at": str(row["started_at"]),
            "updated_at": str(row["updated_at"]),
            "sources": json.loads(row["sources_json"] or "[]"),
            "options": json.loads(row["options_json"] or "{}"),
            "pause_reason": str(row["pause_reason"] or ""),
        }

    def get_latest_unfinished_session(self) -> Optional[dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM scrape_sessions
                WHERE status IN ('PAUSED', 'RUNNING')
                ORDER BY updated_at DESC, rowid DESC
                LIMIT 1
                """
            ).fetchone()
        return self._row_to_session(row) if row is not None else None

    def get_latest_session(self) -> Optional[dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM scrape_sessions ORDER BY updated_at DESC, rowid DESC LIMIT 1"
            ).fetchone()
        return self._row_to_session(row) if row is not None else None

    def mark_checkpoint_unit(self, session_id: str, source: str, unit_key: str) -> None:
        ts = _utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO checkpoint_units (session_id, source, unit_key, completed_at)
                VALUES (?, ?, ?, ?)
                """,
                (session_id, source, unit_key, ts),
            )

    def get_checkpoint_units(self, session_id: str, source: str) -> set[str]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT unit_key FROM checkpoint_units WHERE session_id = ? AND source = ?",
                (session_id, source),
            ).fetchall()
        return {str(r["unit_key"]) for r in rows}

    def save_pending_candidates(
        self,
        session_id: str,
        source: str,
        items: list[tuple[str, dict[str, Any]]],
    ) -> None:
        if not items:
            return
        ts = _utc_now_iso()
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT OR IGNORE INTO pending_candidates (
                    session_id, source, url, payload_json, status, updated_at
                ) VALUES (?, ?, ?, ?, 'PENDING', ?)
                """,
                [
                    (session_id, source, url, json.dumps(payload), ts)
                    for url, payload in items
                    if url
                ],
            )

    def get_pending_candidates(self, session_id: str, source: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT payload_json FROM pending_candidates
                WHERE session_id = ? AND source = ? AND status = 'PENDING'
                ORDER BY rowid ASC
                """,
                (session_id, source),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for row in rows:
            try:
                out.append(json.loads(row["payload_json"]))
            except Exception:
                continue
        return out

    def mark_pending_candidate(
        self,
        session_id: str,
        source: str,
        url: str,
        status: str,
    ) -> None:
        if not url:
            return
        ts = _utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE pending_candidates
                SET status = ?, updated_at = ?
                WHERE session_id = ? AND source = ? AND url = ?
                """,
                (status, ts, session_id, source, url),
            )

    def get_session_progress(self, session_id: str) -> dict[str, Any]:
        """Return per-source unit completion and pending/done/skipped candidate counts."""
        progress: dict[str, dict[str, Any]] = {}
        with self._connect() as conn:
            unit_rows = conn.execute(
                "SELECT source, unit_key FROM checkpoint_units WHERE session_id = ?",
                (session_id,),
            ).fetchall()
            for r in unit_rows:
                src = str(r["source"])
                uk = str(r["unit_key"])
                entry = progress.setdefault(
                    src,
                    {"source_done": False, "units_done": 0, "candidates": {}},
                )
                if uk == "__source_done__":
                    entry["source_done"] = True
                else:
                    entry["units_done"] += 1

            cand_rows = conn.execute(
                """
                SELECT source, status, COUNT(*) AS cnt
                FROM pending_candidates
                WHERE session_id = ?
                GROUP BY source, status
                """,
                (session_id,),
            ).fetchall()
            for r in cand_rows:
                src = str(r["source"])
                st = str(r["status"])
                entry = progress.setdefault(
                    src,
                    {"source_done": False, "units_done": 0, "candidates": {}},
                )
                entry["candidates"][st] = int(r["cnt"])
        return progress

    # ------------------------------------------------------------------
    # Layer 2: cleaning decisions & CV-based evaluation records
    # ------------------------------------------------------------------

    @staticmethod
    def _merge_export_row(
        job: JobOffer,
        ev: Optional[dict[str, Any]],
        cl: Optional[dict[str, Any]],
    ) -> dict[str, Any]:
        data = job.to_dict()
        ev = ev or {}
        cl = cl or {}
        data["tier"] = ev.get("tier", "")
        data["recommendation"] = ev.get("recommendation", "")
        data["pre_score"] = ev.get("pre_score", "")
        data["work_mode"] = cl.get("work_mode", "")
        missing = ev.get("missing_keywords") or []
        data["missing_keywords"] = ", ".join(str(x) for x in missing) if isinstance(missing, list) else str(missing)
        data["filter_reason"] = cl.get("reason", "")
        return data

    def save_cleaning_result(
        self,
        url: str,
        status: str,
        gate_version: str,
        category: str = "",
        reason: str = "",
        work_mode: str = "",
        language_summary: str = "",
        min_years: Optional[int] = None,
        max_years: Optional[int] = None,
        normalized_location: str = "",
    ) -> None:
        now_iso = _utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO job_cleaning (
                    url, gate_version, decision, category, reason,
                    work_mode, language_summary, min_years, max_years, cleaned_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(url) DO UPDATE SET
                    gate_version = excluded.gate_version,
                    decision = excluded.decision,
                    category = excluded.category,
                    reason = excluded.reason,
                    work_mode = excluded.work_mode,
                    language_summary = excluded.language_summary,
                    min_years = excluded.min_years,
                    max_years = excluded.max_years,
                    cleaned_at = excluded.cleaned_at
                """,
                (
                    url,
                    gate_version,
                    status,
                    category,
                    reason,
                    work_mode,
                    language_summary,
                    min_years,
                    max_years,
                    now_iso,
                ),
            )
            if normalized_location:
                conn.execute(
                    "UPDATE jobs SET status = ?, location = ?, updated_at = ? WHERE url = ?",
                    (status, normalized_location, now_iso, url),
                )
            else:
                conn.execute(
                    "UPDATE jobs SET status = ?, updated_at = ? WHERE url = ?",
                    (status, now_iso, url),
                )

    def get_cleaning_versions(self) -> dict[str, str]:
        with self._connect() as conn:
            rows = conn.execute("SELECT url, gate_version FROM job_cleaning").fetchall()
        return {str(r["url"]): str(r["gate_version"] or "") for r in rows}

    def get_cleaning_record(self, url: str) -> Optional[dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM job_cleaning WHERE url = ?", (url,)).fetchone()
        return dict(row) if row is not None else None

    def get_all_cleaning_records(self) -> dict[str, dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM job_cleaning").fetchall()
        return {str(r["url"]): dict(r) for r in rows}

    def restore_filtered_jobs(self, category_or_reason: Optional[str] = None) -> int:
        now_iso = _utc_now_iso()
        filt = (category_or_reason or "").strip().lower()
        with self._connect() as conn:
            if not filt:
                rows = conn.execute(
                    "SELECT url FROM jobs WHERE status = ?",
                    (JobStatus.FILTERED_OUT.value,),
                ).fetchall()
            else:
                like = f"%{filt}%"
                rows = conn.execute(
                    """
                    SELECT j.url FROM jobs j
                    LEFT JOIN job_cleaning c ON c.url = j.url
                    WHERE j.status = ?
                      AND (LOWER(COALESCE(c.category, '')) LIKE ? OR LOWER(COALESCE(c.reason, '')) LIKE ?)
                    """,
                    (JobStatus.FILTERED_OUT.value, like, like),
                ).fetchall()
            urls = [str(r["url"]) for r in rows]
            if not urls:
                return 0
            conn.executemany(
                "UPDATE jobs SET status = ?, updated_at = ? WHERE url = ?",
                [(JobStatus.NEW.value, now_iso, u) for u in urls],
            )
            conn.executemany("DELETE FROM job_cleaning WHERE url = ?", [(u,) for u in urls])
            return len(urls)

    @staticmethod
    def _decode_eval_row(row: sqlite3.Row) -> dict[str, Any]:
        def _jload(raw: Any, fallback: Any) -> Any:
            try:
                return json.loads(raw) if raw else fallback
            except Exception:
                return fallback

        return {
            "url": str(row["url"]),
            "profile_version": str(row["profile_version"] or ""),
            "scoring_version": str(row["scoring_version"] or ""),
            "stage": str(row["stage"] or ""),
            "pre_score": row["pre_score"],
            "final_score": row["final_score"],
            "tier": str(row["tier"] or ""),
            "recommendation": str(row["recommendation"] or ""),
            "confidence": row["confidence"],
            "subscores": _jload(row["subscores_json"], {}),
            "strengths": _jload(row["strengths_json"], []),
            "gaps": _jload(row["gaps_json"], []),
            "missing_keywords": _jload(row["missing_keywords_json"], []),
            "evidence": _jload(row["evidence_json"], []),
            "caps": _jload(row["caps_json"], []),
            "model": str(row["model"] or ""),
            "evaluated_at": str(row["evaluated_at"] or ""),
        }

    def save_evaluation(
        self,
        url: str,
        eval_dict: dict[str, Any],
        new_status: str,
        match_score: int,
        match_reason: str,
    ) -> None:
        now_iso = _utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO job_evaluations (
                    url, profile_version, scoring_version, stage, pre_score, final_score,
                    tier, recommendation, confidence, subscores_json, strengths_json,
                    gaps_json, missing_keywords_json, evidence_json, caps_json, model, evaluated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(url) DO UPDATE SET
                    profile_version = excluded.profile_version,
                    scoring_version = excluded.scoring_version,
                    stage = excluded.stage,
                    pre_score = excluded.pre_score,
                    final_score = excluded.final_score,
                    tier = excluded.tier,
                    recommendation = excluded.recommendation,
                    confidence = excluded.confidence,
                    subscores_json = excluded.subscores_json,
                    strengths_json = excluded.strengths_json,
                    gaps_json = excluded.gaps_json,
                    missing_keywords_json = excluded.missing_keywords_json,
                    evidence_json = excluded.evidence_json,
                    caps_json = excluded.caps_json,
                    model = excluded.model,
                    evaluated_at = excluded.evaluated_at
                """,
                (
                    url,
                    str(eval_dict.get("profile_version") or ""),
                    str(eval_dict.get("scoring_version") or ""),
                    str(eval_dict.get("stage") or ""),
                    eval_dict.get("pre_score"),
                    eval_dict.get("final_score"),
                    str(eval_dict.get("tier") or ""),
                    str(eval_dict.get("recommendation") or ""),
                    eval_dict.get("confidence"),
                    json.dumps(eval_dict.get("subscores") or {}, ensure_ascii=False),
                    json.dumps(eval_dict.get("strengths") or [], ensure_ascii=False),
                    json.dumps(eval_dict.get("gaps") or [], ensure_ascii=False),
                    json.dumps(eval_dict.get("missing_keywords") or [], ensure_ascii=False),
                    json.dumps(eval_dict.get("evidence") or [], ensure_ascii=False),
                    json.dumps(eval_dict.get("caps") or [], ensure_ascii=False),
                    str(eval_dict.get("model") or ""),
                    now_iso,
                ),
            )
            conn.execute(
                """
                UPDATE jobs
                SET match_score = ?,
                    match_reason = ?,
                    status = ?,
                    evaluated_at = ?,
                    updated_at = ?
                WHERE url = ?
                """,
                (int(match_score), match_reason, new_status, now_iso, now_iso, url),
            )

    def get_evaluation(self, url: str) -> Optional[dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM job_evaluations WHERE url = ?", (url,)).fetchone()
        return self._decode_eval_row(row) if row is not None else None

    def get_all_evaluations(self) -> dict[str, dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM job_evaluations").fetchall()
        return {str(r["url"]): self._decode_eval_row(r) for r in rows}

    def get_layer2_stats(self) -> dict[str, Any]:
        with self._connect() as conn:
            tier_rows = conn.execute(
                "SELECT tier, COUNT(*) AS cnt FROM job_evaluations WHERE tier != '' GROUP BY tier"
            ).fetchall()
            stage_rows = conn.execute(
                "SELECT stage, COUNT(*) AS cnt FROM job_evaluations GROUP BY stage"
            ).fetchall()
            cat_rows = conn.execute(
                "SELECT category, COUNT(*) AS cnt FROM job_cleaning "
                "WHERE decision = ? AND category != '' GROUP BY category ORDER BY cnt DESC LIMIT 10",
                (JobStatus.FILTERED_OUT.value,),
            ).fetchall()
        return {
            "tiers": {str(r["tier"]): int(r["cnt"]) for r in tier_rows},
            "stages": {str(r["stage"]): int(r["cnt"]) for r in stage_rows},
            "filter_categories": {str(r["category"]): int(r["cnt"]) for r in cat_rows},
        }

    # ------------------------------------------------------------------
    # Agentic layer: durable artifact audit trail
    # ------------------------------------------------------------------

    def save_agent_artifact(
        self,
        *,
        job_url: str,
        artifact_type: str,
        file_path: str,
        language: str = "",
        provider: str = "",
        model: str = "",
        word_count: int = 0,
        estimated_pages: int = 1,
        revisions: int = 0,
        grounding_warnings: Optional[list[str]] = None,
        metadata: Optional[dict[str, Any]] = None,
    ) -> int:
        """Persist a generated agent artifact record and return its row id."""
        now_iso = _utc_now_iso()
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO agent_artifacts (
                    job_url, artifact_type, file_path, language, provider, model,
                    word_count, estimated_pages, revisions, grounding_warnings_json,
                    metadata_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job_url,
                    artifact_type,
                    str(file_path),
                    language,
                    provider,
                    model,
                    int(word_count),
                    int(estimated_pages),
                    int(revisions),
                    json.dumps(list(grounding_warnings or []), ensure_ascii=False),
                    json.dumps(dict(metadata or {}), ensure_ascii=False),
                    now_iso,
                ),
            )
            return int(cur.lastrowid or 0)

    def get_agent_artifacts(
        self,
        job_url: Optional[str] = None,
        artifact_type: Optional[str] = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """Query persisted agent artifacts ordered newest-first."""
        clauses: list[str] = []
        params: list[Any] = []
        if job_url:
            clauses.append("job_url = ?")
            params.append(job_url)
        if artifact_type:
            clauses.append("artifact_type = ?")
            params.append(artifact_type)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, int(limit)))
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM agent_artifacts {where} ORDER BY id DESC LIMIT ?",
                params,
            ).fetchall()

        def _jload(raw: Any, fallback: Any) -> Any:
            try:
                return json.loads(raw) if raw else fallback
            except Exception:
                return fallback

        out: list[dict[str, Any]] = []
        for r in rows:
            out.append(
                {
                    "id": int(r["id"]),
                    "job_url": str(r["job_url"]),
                    "artifact_type": str(r["artifact_type"]),
                    "file_path": str(r["file_path"]),
                    "language": str(r["language"] or ""),
                    "provider": str(r["provider"] or ""),
                    "model": str(r["model"] or ""),
                    "word_count": int(r["word_count"] or 0),
                    "estimated_pages": int(r["estimated_pages"] or 1),
                    "revisions": int(r["revisions"] or 0),
                    "grounding_warnings": _jload(r["grounding_warnings_json"], []),
                    "metadata": _jload(r["metadata_json"], {}),
                    "created_at": str(r["created_at"] or ""),
                }
            )
        return out

    def get_agent_artifact_counts(self) -> dict[str, int]:
        """Return `{artifact_type: count}` across all persisted agent artifacts."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT artifact_type, COUNT(*) AS cnt FROM agent_artifacts GROUP BY artifact_type"
            ).fetchall()
        return {str(r["artifact_type"]): int(r["cnt"]) for r in rows}

    # ------------------------------------------------------------------
    # Proactive outreach dedup / cooldown ledger
    # ------------------------------------------------------------------

    def is_outreach_on_cooldown(
        self,
        *,
        company: str = "",
        recipient_email: str = "",
        lookback_days: int = 30,
        now: Optional[datetime] = None,
    ) -> Optional[dict[str, Any]]:
        """Return the most recent matching outreach ledger row within `lookback_days`, else None."""
        if int(lookback_days) <= 0:
            return None
        comp_key = _norm_company_key(company)
        email_key = _norm_email_key(recipient_email)
        if not comp_key and not email_key:
            return None

        clauses: list[str] = []
        params: list[Any] = []
        if comp_key:
            clauses.append("company_norm = ?")
            params.append(comp_key)
        if email_key:
            clauses.append("email_norm = ?")
            params.append(email_key)

        ref_now = now or datetime.now(timezone.utc)
        if ref_now.tzinfo is None:
            ref_now = ref_now.replace(tzinfo=timezone.utc)
        cutoff = ref_now.astimezone(timezone.utc) - timedelta(days=int(lookback_days))

        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT id, company, company_norm, recipient_email, email_norm,
                       target_role, source_url, subject, language, provider,
                       account_alias, draft_ref, word_count, drafted_at
                FROM outreach_ledger
                WHERE {' OR '.join(clauses)}
                ORDER BY drafted_at DESC, id DESC
                """,
                params,
            ).fetchall()

        for row in rows:
            dt = _parse_iso_datetime(str(row["drafted_at"] or ""))
            if dt is None or dt < cutoff:
                continue
            comp_hit = bool(comp_key and str(row["company_norm"]) == comp_key)
            email_hit = bool(email_key and str(row["email_norm"]) == email_key)
            if comp_hit and email_hit:
                match_on = "both"
            elif comp_hit:
                match_on = "company"
            else:
                match_on = "email"
            return {
                "id": int(row["id"]),
                "company": str(row["company"]),
                "recipient_email": str(row["recipient_email"]),
                "target_role": str(row["target_role"] or ""),
                "source_url": str(row["source_url"] or ""),
                "draft_ref": str(row["draft_ref"] or ""),
                "drafted_at": str(row["drafted_at"] or ""),
                "match_on": match_on,
            }
        return None

    def record_outreach_draft(
        self,
        *,
        company: str,
        recipient_email: str,
        target_role: str = "",
        source_url: str = "",
        hook: str = "",
        subject: str = "",
        body: str = "",
        language: str = "",
        provider: str = "",
        account_alias: str = "",
        draft_ref: str = "",
        word_count: int = 0,
        drafted_at: Optional[str] = None,
    ) -> int:
        """Record a saved outreach draft in the cooldown ledger and return its row id."""
        ts = drafted_at or _utc_now_iso()
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO outreach_ledger (
                    company, company_norm, recipient_email, email_norm,
                    target_role, source_url, hook, subject, body, language,
                    provider, account_alias, draft_ref, word_count, drafted_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    (company or "").strip(),
                    _norm_company_key(company),
                    (recipient_email or "").strip(),
                    _norm_email_key(recipient_email),
                    (target_role or "").strip(),
                    (source_url or "").strip(),
                    (hook or "").strip(),
                    (subject or "").strip(),
                    (body or "").strip(),
                    (language or "").strip().lower(),
                    (provider or "").strip().lower(),
                    (account_alias or "").strip().lower(),
                    str(draft_ref or ""),
                    int(word_count or 0),
                    ts,
                ),
            )
            return int(cur.lastrowid or 0)

    def backfill_outreach_bodies(self, bodies_by_ref: dict[str, str]) -> int:
        """Persist hydrated email bodies into `outreach_ledger` rows missing a local body."""
        if not bodies_by_ref:
            return 0
        updated = 0
        with self._connect() as conn:
            for draft_ref, raw_body in bodies_by_ref.items():
                ref = str(draft_ref or "").strip()
                text = (raw_body or "").strip()
                if not ref or not text:
                    continue
                cur = conn.execute(
                    "UPDATE outreach_ledger SET body = ? WHERE draft_ref = ? AND (body IS NULL OR body = '')",
                    (text, ref),
                )
                updated += int(cur.rowcount or 0)
        return updated

    def get_outreach_history(self, limit: int = 50) -> list[dict[str, Any]]:
        """Return recent outreach ledger records ordered newest-first."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM outreach_ledger ORDER BY drafted_at DESC, id DESC LIMIT ?",
                (max(1, int(limit)),),
            ).fetchall()
        return [dict(r) for r in rows]

    def count_recent_outreach_companies(self, window_days: int = 7) -> int:
        """Count distinct companies drafted in `outreach_ledger` within the last `window_days` days."""
        if int(window_days) <= 0:
            return 0
        cutoff = (
            datetime.now(timezone.utc) - timedelta(days=int(window_days))
        ).replace(microsecond=0).isoformat()
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT COUNT(DISTINCT company_norm) AS cnt
                FROM outreach_ledger
                WHERE drafted_at >= ? AND company_norm != ''
                """,
                (cutoff,),
            ).fetchone()
        return int(row["cnt"] or 0) if row is not None else 0

    # ------------------------------------------------------------------
    # Persistent company deduplication ledger (`seen_companies`)
    # ------------------------------------------------------------------

    @staticmethod
    def _decode_seen_row(row: sqlite3.Row) -> dict[str, Any]:
        primary = str(row["root_domain"] or "").strip().lower()
        extras_raw = row["extra_domains_json"] or "[]"
        try:
            extras = json.loads(extras_raw) if isinstance(extras_raw, str) else list(extras_raw)
        except Exception:
            extras = []
        domains: list[str] = []
        seen: set[str] = set()
        for dom in (primary, *(str(d or "").strip().lower() for d in extras if d)):
            if dom and dom not in seen:
                seen.add(dom)
                domains.append(dom)
        return {
            "id": int(row["id"]),
            "canonical_name": str(row["canonical_name"] or ""),
            "root_domain": primary,
            "extra_domains": [d for d in domains if d != primary],
            "domains": domains,
            "company": str(row["company"] or ""),
            "target_role": str(row["target_role"] or ""),
            "source_url": str(row["source_url"] or ""),
            "first_seen_at": str(row["first_seen_at"] or ""),
            "updated_at": str(row["updated_at"] or ""),
            "status": str(row["status"] or "discovered"),
        }

    @staticmethod
    def _merge_seen_domains(
        *,
        root_domain: str = "",
        extra_domains: Optional[Sequence[str]] = None,
        source_url: str = "",
        recipient_emails: Sequence[str] = (),
    ) -> tuple[str, list[str]]:
        merged: list[str] = []
        seen: set[str] = set()
        candidates: list[str] = []
        if root_domain:
            candidates.append(extract_root_domain(root_domain, ignore_shared=True))
        for dom in extra_domains or ():
            candidates.append(extract_root_domain(str(dom or ""), ignore_shared=True))
        candidates.extend(
            extract_candidate_domains(
                source_url=source_url,
                recipient_emails=recipient_emails,
            )
        )
        for dom in candidates:
            if dom and dom not in seen:
                seen.add(dom)
                merged.append(dom)
        primary = merged[0] if merged else ""
        return primary, merged[1:]

    @classmethod
    def _record_seen_company_conn(
        cls,
        conn: sqlite3.Connection,
        *,
        company: str,
        root_domain: str = "",
        extra_domains: Optional[Sequence[str]] = None,
        target_role: str = "",
        source_url: str = "",
        recipient_emails: Sequence[str] = (),
        status: str = "drafted",
        first_seen_at: Optional[str] = None,
    ) -> int:
        clean_company = (company or "").strip()
        canon = canonicalize_company_name(clean_company)
        primary_dom, other_doms = cls._merge_seen_domains(
            root_domain=root_domain,
            extra_domains=extra_domains,
            source_url=source_url,
            recipient_emails=recipient_emails,
        )
        all_new_doms = [d for d in (primary_dom, *other_doms) if d]
        if not canon and not all_new_doms:
            return 0

        existing_row: Optional[sqlite3.Row] = None
        clauses: list[str] = []
        params: list[Any] = []
        if canon:
            clauses.append("canonical_name = ?")
            params.append(canon)
        if primary_dom:
            clauses.append("root_domain = ?")
            params.append(primary_dom)
        if clauses:
            existing_row = conn.execute(
                f"SELECT * FROM seen_companies WHERE {' OR '.join(clauses)} ORDER BY id ASC LIMIT 1",
                params,
            ).fetchone()

        if existing_row is None and all_new_doms:
            for row in conn.execute("SELECT * FROM seen_companies ORDER BY id ASC").fetchall():
                decoded = cls._decode_seen_row(row)
                if set(all_new_doms) & set(decoded["domains"]):
                    existing_row = row
                    break

        now_iso = _utc_now_iso()
        seen_ts = first_seen_at or now_iso
        clean_status = (status or "discovered").strip().lower()
        clean_role = (target_role or "").strip()
        clean_url = (source_url or "").strip()

        if existing_row is not None:
            decoded = cls._decode_seen_row(existing_row)
            merged_doms: list[str] = []
            seen_doms: set[str] = set()
            for dom in (*decoded["domains"], *all_new_doms):
                if dom and dom not in seen_doms:
                    seen_doms.add(dom)
                    merged_doms.append(dom)
            new_primary = decoded["root_domain"] or (merged_doms[0] if merged_doms else "")
            new_extras = [d for d in merged_doms if d != new_primary]
            new_canon = decoded["canonical_name"] or canon
            new_company = decoded["company"] or clean_company
            new_role = decoded["target_role"] or clean_role
            new_url = decoded["source_url"] or clean_url
            conn.execute(
                """
                UPDATE seen_companies
                SET canonical_name = ?,
                    root_domain = ?,
                    extra_domains_json = ?,
                    company = ?,
                    target_role = ?,
                    source_url = ?,
                    updated_at = ?,
                    status = ?
                WHERE id = ?
                """,
                (
                    new_canon,
                    new_primary,
                    json.dumps(new_extras, ensure_ascii=False),
                    new_company,
                    new_role,
                    new_url,
                    now_iso,
                    clean_status,
                    int(existing_row["id"]),
                ),
            )
            return int(existing_row["id"])

        cur = conn.execute(
            """
            INSERT INTO seen_companies (
                canonical_name, root_domain, extra_domains_json,
                company, target_role, source_url,
                first_seen_at, updated_at, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                canon,
                primary_dom,
                json.dumps(other_doms, ensure_ascii=False),
                clean_company,
                clean_role,
                clean_url,
                seen_ts,
                now_iso,
                clean_status,
            ),
        )
        return int(cur.lastrowid or 0)

    @classmethod
    def _backfill_seen_companies_conn(cls, conn: sqlite3.Connection) -> None:
        """Idempotently seed `seen_companies` from any pre-existing `outreach_ledger` rows."""
        has_ledger = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='outreach_ledger'"
        ).fetchone()
        if not has_ledger:
            return
        ledger_rows = conn.execute(
            "SELECT company, recipient_email, target_role, source_url, drafted_at "
            "FROM outreach_ledger ORDER BY drafted_at ASC, id ASC"
        ).fetchall()
        for r in ledger_rows:
            company = str(r["company"] or "").strip()
            email = str(r["recipient_email"] or "").strip()
            src_url = str(r["source_url"] or "").strip()
            canon = canonicalize_company_name(company)
            doms = extract_candidate_domains(source_url=src_url, recipient_emails=[email] if email else ())
            exists = False
            if canon:
                row = conn.execute(
                    "SELECT 1 FROM seen_companies WHERE canonical_name = ? LIMIT 1",
                    (canon,),
                ).fetchone()
                exists = row is not None
            if not exists and doms:
                row = conn.execute(
                    "SELECT 1 FROM seen_companies WHERE root_domain = ? LIMIT 1",
                    (doms[0],),
                ).fetchone()
                exists = row is not None
            if not exists:
                cls._record_seen_company_conn(
                    conn,
                    company=company,
                    target_role=str(r["target_role"] or ""),
                    source_url=src_url,
                    recipient_emails=[email] if email else (),
                    status="drafted",
                    first_seen_at=str(r["drafted_at"] or "") or None,
                )

    def record_seen_company(
        self,
        *,
        company: str,
        root_domain: str = "",
        extra_domains: Optional[Sequence[str]] = None,
        target_role: str = "",
        source_url: str = "",
        recipient_emails: Sequence[str] = (),
        status: str = "drafted",
        first_seen_at: Optional[str] = None,
    ) -> int:
        """Insert or update a company in the persistent `seen_companies` deduplication ledger."""
        with self._connect() as conn:
            return self._record_seen_company_conn(
                conn,
                company=company,
                root_domain=root_domain,
                extra_domains=extra_domains,
                target_role=target_role,
                source_url=source_url,
                recipient_emails=recipient_emails,
                status=status,
                first_seen_at=first_seen_at,
            )

    def get_seen_companies(self) -> list[dict[str, Any]]:
        """Return all companies in `seen_companies`, ordered newest-first."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM seen_companies ORDER BY first_seen_at DESC, id DESC"
            ).fetchall()
        return [self._decode_seen_row(r) for r in rows]

    def is_company_seen(
        self,
        *,
        company: str = "",
        source_url: str = "",
        recipient_emails: Sequence[str] = (),
    ) -> Optional[dict[str, Any]]:
        """Return the matching `seen_companies` entry if canonical_name or any root domain was seen."""
        canon = canonicalize_company_name(company)
        doms = set(
            extract_candidate_domains(
                source_url=source_url,
                recipient_emails=recipient_emails,
            )
        )
        if not canon and not doms:
            return None
        for entry in self.get_seen_companies():
            canon_hit = bool(canon and entry["canonical_name"] and entry["canonical_name"] == canon)
            domain_hit = bool(doms and (doms & set(entry["domains"])))
            if canon_hit or domain_hit:
                if canon_hit and domain_hit:
                    match_on = "both"
                elif canon_hit:
                    match_on = "canonical_name"
                else:
                    match_on = "root_domain"
                matched = dict(entry)
                matched["match_on"] = match_on
                return matched
        return None
