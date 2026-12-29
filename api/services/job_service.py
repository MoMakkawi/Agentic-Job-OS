"""Job opportunities query, status mutation, and motivation letter editing service."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

from api.exceptions.errors import BadRequestError, NotFoundError
from shared.models import JobOffer, SearchConfig

_HAS_LETTER_EXPR = (
    "(TRIM(COALESCE(j.letter_path, '')) != '' OR EXISTS ("
    "SELECT 1 FROM agent_artifacts a "
    "WHERE a.job_url = j.url AND a.artifact_type = 'motivation_letter'"
    "))"
)

_SORT_COLUMNS: dict[str, str] = {
    "match_score": "j.match_score",
    "tier": "CASE UPPER(COALESCE(e.tier, '')) WHEN 'A' THEN 1 WHEN 'B' THEN 2 WHEN 'C' THEN 3 WHEN 'D' THEN 4 ELSE 99 END",
    "location": "LOWER(COALESCE(NULLIF(TRIM(j.location), ''), 'france'))",
    "fetched_at": "j.fetched_at",
    "posted_date": "SUBSTR(COALESCE(NULLIF(TRIM(j.posted_date), ''), j.fetched_at), 1, 10)",
    "updated_at": "j.updated_at",
    "company": "LOWER(j.company)",
    "title": "LOWER(j.title)",
    "status": "j.status",
    "id": "j.id",
    "contract_type": "LOWER(COALESCE(j.contract_type, ''))",
    "language": "LOWER(COALESCE(j.language, ''))",
    "source": "LOWER(COALESCE(j.source, ''))",
    "easy_apply": "CASE WHEN LOWER(COALESCE(j.easy_apply, '')) IN ('yes', 'true', '1') THEN 1 ELSE 0 END",
    "has_letter": f"CASE WHEN {_HAS_LETTER_EXPR} THEN 1 ELSE 0 END",
}

_SORT_ALIASES: dict[str, str] = {
    "score": "match_score",
    "match": "match_score",
    "contract": "contract_type",
    "lang": "language",
    "effort": "easy_apply",
    "letter": "has_letter",
    "age": "posted_date",
}

_SOURCE_LABELS: dict[str, str] = {
    "welcometothejungle": "WTTJ",
    "hellowork": "HelloWork",
    "glassdoor": "Glassdoor",
    "jobteaser": "JobTeaser",
    "startupmap": "StartupMap",
    "stationf": "Station F",
    "ats_boards": "ATS Boards",
    "companies": "Direct Sites",
}


def _jload(raw: Any, fallback: Any) -> Any:
    if not raw:
        return fallback
    try:
        return json.loads(raw)
    except Exception:
        return fallback


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


class JobQueryService:
    """Parameterized queries & safe edits across `jobs`, `job_cleaning`, `job_evaluations`, `agent_artifacts`."""

    def __init__(self, db_path: str | Path, app_config: Optional[SearchConfig] = None) -> None:
        self.db_path = Path(db_path)
        self.app_config = app_config

    def _open(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 5000")
        return conn

    def _latest_scrape_cutoff(self, conn: sqlite3.Connection) -> tuple[Optional[str], int, Optional[str]]:
        """Return `(run_at, new_count, date_prefix)` for the most recent scrape run."""
        try:
            row = conn.execute(
                "SELECT run_at, new_count FROM runs ORDER BY id DESC LIMIT 1"
            ).fetchone()
            if row and row["run_at"]:
                run_at = str(row["run_at"])
                date_prefix = run_at[:10]
                return run_at, int(row["new_count"] or 0), date_prefix
        except sqlite3.OperationalError:
            pass
        return None, 0, None

    def get_summary(self) -> dict[str, Any]:
        with closing(self._open()) as conn:
            last_scrape_at, last_scrape_new, date_prefix = self._latest_scrape_cutoff(conn)

            total_active = int(
                conn.execute(
                    "SELECT COUNT(*) FROM jobs WHERE UPPER(status) NOT IN ('DUPLICATE', 'FILTERED_OUT')"
                ).fetchone()[0]
            )
            high_match = int(
                conn.execute(
                    """
                    SELECT COUNT(*) FROM jobs j
                    JOIN job_evaluations e ON e.url = j.url
                    WHERE UPPER(j.status) != 'DUPLICATE' AND UPPER(COALESCE(e.tier, '')) IN ('A', 'B')
                    """
                ).fetchone()[0]
            )
            easy_apply = int(
                conn.execute(
                    """
                    SELECT COUNT(*) FROM jobs
                    WHERE UPPER(status) NOT IN ('DUPLICATE', 'FILTERED_OUT')
                      AND LOWER(COALESCE(easy_apply, '')) IN ('yes', 'true', '1')
                    """
                ).fetchone()[0]
            )
            drafted_count = int(
                conn.execute("SELECT COUNT(*) FROM jobs WHERE UPPER(status) = 'DRAFTED'").fetchone()[0]
            )
            applied_count = int(
                conn.execute("SELECT COUNT(*) FROM jobs WHERE UPPER(status) = 'APPLIED'").fetchone()[0]
            )
            shortlisted_count = int(
                conn.execute("SELECT COUNT(*) FROM jobs WHERE UPPER(status) = 'SHORTLISTED'").fetchone()[0]
            )

            new_scrape_count = 0
            if date_prefix:
                new_scrape_count = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM jobs WHERE UPPER(status) != 'DUPLICATE' AND fetched_at LIKE ?",
                        (f"{date_prefix}%",),
                    ).fetchone()[0]
                )

            raw_sources = conn.execute(
                """
                SELECT
                    CASE
                        WHEN LOWER(source) LIKE 'ats:%' THEN 'ats_boards'
                        WHEN LOWER(source) LIKE 'company:%' THEN 'companies'
                        ELSE LOWER(source)
                    END AS grp,
                    COUNT(*) AS cnt
                FROM jobs
                WHERE UPPER(status) != 'DUPLICATE'
                GROUP BY grp
                ORDER BY cnt DESC
                """
            ).fetchall()

        sources = [
            {
                "key": str(r["grp"] or "other"),
                "label": _SOURCE_LABELS.get(str(r["grp"] or ""), str(r["grp"] or "Other")),
                "count": int(r["cnt"]),
            }
            for r in raw_sources
            if str(r["grp"] or "").strip()
        ]

        return {
            "total_active": total_active,
            "new_scrape_count": new_scrape_count,
            "high_match_count": high_match,
            "easy_apply_count": easy_apply,
            "drafted_count": drafted_count,
            "applied_count": applied_count,
            "shortlisted_count": shortlisted_count,
            "last_scrape_at": last_scrape_at,
            "last_scrape_new": last_scrape_new,
            "sources": sources,
        }

    def _build_order_clause(self, col_key: str, direction: str) -> str:
        """Build a NULL-safe SQL ORDER BY term for a single allowlisted column."""
        if col_key == "match_score":
            return f"CASE WHEN j.match_score IS NULL THEN 1 ELSE 0 END ASC, j.match_score {direction}"
        if col_key == "tier":
            return (
                "CASE WHEN UPPER(COALESCE(e.tier, '')) IN ('A','B','C','D') THEN 0 ELSE 1 END ASC, "
                f"{_SORT_COLUMNS['tier']} {direction}"
            )
        return f"{_SORT_COLUMNS[col_key]} {direction}"

    def _build_order_by(
        self,
        sort: Optional[str],
        sort_by: str = "match_score",
        sort_order: str = "desc",
    ) -> str:
        """Build a safe allowlisted multi-column SQL ORDER BY clause."""
        clauses: list[str] = []
        seen: set[str] = set()

        if sort and sort.strip():
            for raw_part in sort.split(","):
                part = raw_part.strip()
                if not part:
                    continue
                if ":" in part:
                    raw_col, raw_dir = part.split(":", 1)
                else:
                    raw_col, raw_dir = part, "desc"
                col_key = raw_col.strip().lower()
                col_key = _SORT_ALIASES.get(col_key, col_key)
                if col_key not in _SORT_COLUMNS or col_key in seen:
                    continue
                seen.add(col_key)
                direction = "ASC" if raw_dir.strip().lower() == "asc" else "DESC"
                clauses.append(self._build_order_clause(col_key, direction))
                if len(clauses) >= 5:
                    break

        if not clauses:
            col_key = _SORT_ALIASES.get(sort_by.strip().lower(), sort_by.strip().lower())
            if col_key not in _SORT_COLUMNS:
                col_key = "match_score"
            direction = "ASC" if sort_order.strip().lower() == "asc" else "DESC"
            clauses.append(self._build_order_clause(col_key, direction))
            seen.add(col_key)

        if "id" not in seen:
            clauses.append("j.id DESC")
        return ", ".join(clauses)

    def _build_filter_clauses(
        self,
        conn: sqlite3.Connection,
        *,
        status: Optional[str] = None,
        source: Optional[str] = None,
        title: Optional[str] = None,
        id_filter: Optional[str] = None,
        company: Optional[str] = None,
        location: Optional[str] = None,
        contract_type: Optional[str] = None,
        language: Optional[str] = None,
        tier: Optional[str] = None,
        work_mode: Optional[str] = None,
        min_score: Optional[int] = None,
        max_score: Optional[int] = None,
        max_age_days: Optional[int] = None,
        has_letter: Optional[bool] = None,
        easy_apply: Optional[bool] = None,
        new_scrape: Optional[bool] = None,
        exclude_duplicates: bool = True,
        q: Optional[str] = None,
    ) -> tuple[list[str], list[Any], Optional[str], bool]:
        """Return `(clauses, params, date_prefix, empty_short_circuit)`."""
        clauses: list[str] = []
        params: list[Any] = []

        if status:
            statuses = [s.strip().upper() for s in status.split(",") if s.strip()]
            if statuses:
                placeholders = ",".join("?" for _ in statuses)
                clauses.append(f"j.status IN ({placeholders})")
                params.extend(statuses)
        elif exclude_duplicates:
            clauses.append("UPPER(j.status) != 'DUPLICATE'")

        if source:
            sources_list = [s.strip().lower() for s in source.split(",") if s.strip()]
            if sources_list:
                src_parts: list[str] = []
                for src_low in sources_list:
                    if src_low == "ats_boards":
                        src_parts.append("(LOWER(j.source) LIKE 'ats:%' OR LOWER(j.source) = 'ats_boards')")
                    elif src_low == "companies":
                        src_parts.append("(LOWER(j.source) LIKE 'company:%' OR LOWER(j.source) = 'companies')")
                    else:
                        src_parts.append("LOWER(j.source) = ?")
                        params.append(src_low)
                clauses.append(f"({' OR '.join(src_parts)})")
        if title:
            clauses.append("LOWER(j.title) LIKE ?")
            params.append(f"%{title.strip().lower()}%")
        if id_filter:
            cleaned_id = id_filter.strip().lstrip("#").strip()
            if cleaned_id:
                clauses.append("CAST(j.id AS TEXT) LIKE ?")
                params.append(f"%{cleaned_id}%")
        if company:
            clauses.append("LOWER(j.company) LIKE ?")
            params.append(f"%{company.strip().lower()}%")
        if location:
            clauses.append("LOWER(j.location) LIKE ?")
            params.append(f"%{location.strip().lower()}%")
        if contract_type:
            contracts = [c.strip().lower() for c in contract_type.split(",") if c.strip()]
            if contracts:
                clauses.append(f"({' OR '.join('LOWER(j.contract_type) LIKE ?' for _ in contracts)})")
                params.extend(f"%{c}%" for c in contracts)
        if language:
            langs = [lg.strip().lower() for lg in language.split(",") if lg.strip()]
            if langs:
                clauses.append(f"({' OR '.join('LOWER(j.language) LIKE ?' for _ in langs)})")
                params.extend(f"{lg}%" for lg in langs)
        if tier:
            tiers = [t.strip().upper() for t in tier.split(",") if t.strip()]
            if tiers:
                placeholders = ",".join("?" for _ in tiers)
                clauses.append(f"UPPER(COALESCE(e.tier, '')) IN ({placeholders})")
                params.extend(tiers)
        if work_mode:
            modes = [m.strip().lower() for m in work_mode.split(",") if m.strip()]
            if modes:
                placeholders = ",".join("?" for _ in modes)
                clauses.append(f"LOWER(COALESCE(c.work_mode, '')) IN ({placeholders})")
                params.extend(modes)
        if min_score is not None:
            clauses.append("j.match_score IS NOT NULL AND j.match_score >= ?")
            params.append(int(min_score))
        if max_score is not None:
            clauses.append("j.match_score IS NOT NULL AND j.match_score <= ?")
            params.append(int(max_score))
        if max_age_days is not None:
            cutoff_date = (datetime.now(timezone.utc) - timedelta(days=int(max_age_days))).date().isoformat()
            clauses.append("SUBSTR(COALESCE(NULLIF(TRIM(j.posted_date), ''), j.fetched_at), 1, 10) >= ?")
            params.append(cutoff_date)
        if has_letter is True:
            clauses.append(_HAS_LETTER_EXPR)
        elif has_letter is False:
            clauses.append(f"NOT {_HAS_LETTER_EXPR}")
        if easy_apply is True:
            clauses.append("LOWER(COALESCE(j.easy_apply, '')) IN ('yes', 'true', '1')")
        elif easy_apply is False:
            clauses.append("LOWER(COALESCE(j.easy_apply, '')) NOT IN ('yes', 'true', '1')")
        if q:
            like = f"%{q.strip().lower()}%"
            clauses.append(
                "(LOWER(j.title) LIKE ? OR LOWER(j.company) LIKE ? OR LOWER(j.description) LIKE ? OR LOWER(j.location) LIKE ? OR CAST(j.id AS TEXT) LIKE ?)"
            )
            params.extend([like, like, like, like, like])

        _, _, date_prefix = self._latest_scrape_cutoff(conn)
        if new_scrape is True and date_prefix:
            clauses.append("j.fetched_at LIKE ?")
            params.append(f"{date_prefix}%")
        elif new_scrape is True and not date_prefix:
            return clauses, params, date_prefix, True

        return clauses, params, date_prefix, False

    def list_jobs(
        self,
        *,
        status: Optional[str] = None,
        source: Optional[str] = None,
        title: Optional[str] = None,
        id_filter: Optional[str] = None,
        company: Optional[str] = None,
        location: Optional[str] = None,
        contract_type: Optional[str] = None,
        language: Optional[str] = None,
        tier: Optional[str] = None,
        work_mode: Optional[str] = None,
        min_score: Optional[int] = None,
        max_score: Optional[int] = None,
        max_age_days: Optional[int] = None,
        has_letter: Optional[bool] = None,
        easy_apply: Optional[bool] = None,
        new_scrape: Optional[bool] = None,
        exclude_duplicates: bool = True,
        q: Optional[str] = None,
        sort: Optional[str] = None,
        sort_by: str = "match_score",
        sort_order: str = "desc",
        limit: int = 25,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        order_by = self._build_order_by(sort, sort_by=sort_by, sort_order=sort_order)

        with closing(self._open()) as conn:
            clauses, params, date_prefix, empty = self._build_filter_clauses(
                conn,
                status=status,
                source=source,
                title=title,
                id_filter=id_filter,
                company=company,
                location=location,
                contract_type=contract_type,
                language=language,
                tier=tier,
                work_mode=work_mode,
                min_score=min_score,
                max_score=max_score,
                max_age_days=max_age_days,
                has_letter=has_letter,
                easy_apply=easy_apply,
                new_scrape=new_scrape,
                exclude_duplicates=exclude_duplicates,
                q=q,
            )
            if empty:
                return [], 0

            where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            sql_base = f"""
                FROM jobs j
                LEFT JOIN job_evaluations e ON e.url = j.url
                LEFT JOIN job_cleaning c ON c.url = j.url
                {where}
            """
            total_row = conn.execute(f"SELECT COUNT(*) AS cnt {sql_base}", params).fetchone()
            total = int(total_row["cnt"]) if total_row else 0
            rows = conn.execute(
                f"""
                SELECT
                    j.id, j.job_id, j.source, j.title, j.company, j.location,
                    j.contract_type, j.posted_date, j.url, j.language, j.status,
                    j.match_score, j.easy_apply, j.years_required, j.letter_path,
                    j.fetched_at, j.last_seen_at, j.updated_at,
                    CASE WHEN {_HAS_LETTER_EXPR} THEN 1 ELSE 0 END AS has_letter_flag,
                    e.tier, e.recommendation, c.work_mode
                {sql_base}
                ORDER BY {order_by}
                LIMIT ? OFFSET ?
                """,
                [*params, max(1, int(limit)), max(0, int(offset))],
            ).fetchall()

        items = [
            {
                "id": int(r["id"]),
                "job_id": str(r["job_id"] or ""),
                "source": str(r["source"] or ""),
                "title": str(r["title"] or ""),
                "company": str(r["company"] or ""),
                "location": str(r["location"] or ""),
                "contract_type": str(r["contract_type"] or ""),
                "posted_date": str(r["posted_date"] or ""),
                "url": str(r["url"] or ""),
                "language": str(r["language"] or ""),
                "status": str(r["status"] or ""),
                "match_score": r["match_score"],
                "tier": str(r["tier"]) if r["tier"] else None,
                "recommendation": str(r["recommendation"]) if r["recommendation"] else None,
                "work_mode": str(r["work_mode"]) if r["work_mode"] else None,
                "easy_apply": str(r["easy_apply"] or ""),
                "years_required": str(r["years_required"] or ""),
                "has_letter": bool(r["has_letter_flag"]),
                "is_new_scrape": bool(date_prefix and str(r["fetched_at"] or "").startswith(date_prefix)),
                "fetched_at": str(r["fetched_at"] or ""),
                "last_seen_at": str(r["last_seen_at"] or ""),
                "updated_at": str(r["updated_at"] or ""),
            }
            for r in rows
        ]
        return items, total

    def list_job_ids(
        self,
        *,
        status: Optional[str] = None,
        source: Optional[str] = None,
        title: Optional[str] = None,
        id_filter: Optional[str] = None,
        company: Optional[str] = None,
        location: Optional[str] = None,
        contract_type: Optional[str] = None,
        language: Optional[str] = None,
        tier: Optional[str] = None,
        work_mode: Optional[str] = None,
        min_score: Optional[int] = None,
        max_score: Optional[int] = None,
        max_age_days: Optional[int] = None,
        has_letter: Optional[bool] = None,
        easy_apply: Optional[bool] = None,
        new_scrape: Optional[bool] = None,
        exclude_duplicates: bool = True,
        q: Optional[str] = None,
        sort: Optional[str] = None,
        sort_by: str = "match_score",
        sort_order: str = "desc",
        skip_existing_letter: bool = False,
        limit: Optional[int] = None,
    ) -> dict[str, Any]:
        order_by = self._build_order_by(sort, sort_by=sort_by, sort_order=sort_order)

        with closing(self._open()) as conn:
            clauses, params, _date_prefix, empty = self._build_filter_clauses(
                conn,
                status=status,
                source=source,
                title=title,
                id_filter=id_filter,
                company=company,
                location=location,
                contract_type=contract_type,
                language=language,
                tier=tier,
                work_mode=work_mode,
                min_score=min_score,
                max_score=max_score,
                max_age_days=max_age_days,
                has_letter=has_letter,
                easy_apply=easy_apply,
                new_scrape=new_scrape,
                exclude_duplicates=exclude_duplicates,
                q=q,
            )
            if empty:
                return {
                    "total": 0,
                    "with_letter_count": 0,
                    "without_letter_count": 0,
                    "ids": [],
                }

            where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            sql_base = f"""
                FROM jobs j
                LEFT JOIN job_evaluations e ON e.url = j.url
                LEFT JOIN job_cleaning c ON c.url = j.url
                {where}
            """
            counts_row = conn.execute(
                f"""
                SELECT
                    COUNT(*) AS total,
                    SUM(CASE WHEN {_HAS_LETTER_EXPR} THEN 1 ELSE 0 END) AS with_letter_count
                {sql_base}
                """,
                params,
            ).fetchone()
            total = int(counts_row["total"] or 0) if counts_row else 0
            with_letter_count = int(counts_row["with_letter_count"] or 0) if counts_row else 0
            without_letter_count = max(0, total - with_letter_count)

            id_clauses = list(clauses)
            if skip_existing_letter:
                id_clauses.append(f"NOT {_HAS_LETTER_EXPR}")
            id_where = f"WHERE {' AND '.join(id_clauses)}" if id_clauses else ""
            id_sql = f"""
                SELECT j.id
                FROM jobs j
                LEFT JOIN job_evaluations e ON e.url = j.url
                LEFT JOIN job_cleaning c ON c.url = j.url
                {id_where}
                ORDER BY {order_by}
            """
            id_params = list(params)
            if limit is not None and limit > 0:
                id_sql += " LIMIT ?"
                id_params.append(int(limit))
            rows = conn.execute(id_sql, id_params).fetchall()

        return {
            "total": total,
            "with_letter_count": with_letter_count,
            "without_letter_count": without_letter_count,
            "ids": [int(r["id"]) for r in rows],
        }

    def get_job(self, job_identifier: str) -> dict[str, Any]:
        ident = (job_identifier or "").strip()
        if not ident:
            raise NotFoundError("JOB_NOT_FOUND", "Job identifier is required.")

        with closing(self._open()) as conn:
            row = None
            if ident.isdigit():
                row = conn.execute("SELECT * FROM jobs WHERE id = ?", (int(ident),)).fetchone()
            if row is None:
                row = conn.execute("SELECT * FROM jobs WHERE job_id = ? LIMIT 1", (ident,)).fetchone()
            if row is None:
                raise NotFoundError("JOB_NOT_FOUND", f"Job '{ident}' was not found.")

            url = str(row["url"])
            clean_row = conn.execute(
                "SELECT * FROM job_cleaning WHERE url = ?", (url,)
            ).fetchone()
            eval_row = conn.execute(
                "SELECT * FROM job_evaluations WHERE url = ?", (url,)
            ).fetchone()
            art_rows = conn.execute(
                "SELECT * FROM agent_artifacts WHERE job_url = ? ORDER BY id DESC",
                (url,),
            ).fetchall()

        cleaning = None
        if clean_row is not None:
            cleaning = {
                "decision": str(clean_row["decision"] or ""),
                "category": str(clean_row["category"] or ""),
                "reason": str(clean_row["reason"] or ""),
                "work_mode": str(clean_row["work_mode"] or ""),
                "language_summary": str(clean_row["language_summary"] or ""),
                "min_years": clean_row["min_years"],
                "max_years": clean_row["max_years"],
                "cleaned_at": str(clean_row["cleaned_at"] or ""),
            }

        evaluation = None
        if eval_row is not None:
            evaluation = {
                "stage": str(eval_row["stage"] or ""),
                "pre_score": eval_row["pre_score"],
                "final_score": eval_row["final_score"],
                "tier": str(eval_row["tier"] or ""),
                "recommendation": str(eval_row["recommendation"] or ""),
                "confidence": eval_row["confidence"],
                "subscores": _jload(eval_row["subscores_json"], {}),
                "strengths": _jload(eval_row["strengths_json"], []),
                "gaps": _jload(eval_row["gaps_json"], []),
                "missing_keywords": _jload(eval_row["missing_keywords_json"], []),
                "caps": _jload(eval_row["caps_json"], []),
                "model": str(eval_row["model"] or ""),
                "evaluated_at": str(eval_row["evaluated_at"] or ""),
            }

        artifacts = [
            {
                "id": int(a["id"]),
                "artifact_type": str(a["artifact_type"] or ""),
                "file_path": str(a["file_path"] or ""),
                "language": str(a["language"] or ""),
                "provider": str(a["provider"] or ""),
                "model": str(a["model"] or ""),
                "word_count": int(a["word_count"] or 0),
                "estimated_pages": int(a["estimated_pages"] or 1),
                "revisions": int(a["revisions"] or 0),
                "grounding_warnings": _jload(a["grounding_warnings_json"], []),
                "created_at": str(a["created_at"] or ""),
            }
            for a in art_rows
        ]

        return {
            "id": int(row["id"]),
            "job_id": str(row["job_id"] or ""),
            "source": str(row["source"] or ""),
            "title": str(row["title"] or ""),
            "company": str(row["company"] or ""),
            "location": str(row["location"] or ""),
            "contract_type": str(row["contract_type"] or ""),
            "posted_date": str(row["posted_date"] or ""),
            "url": url,
            "language": str(row["language"] or ""),
            "status": str(row["status"] or ""),
            "match_score": row["match_score"],
            "tier": evaluation["tier"] if evaluation else None,
            "recommendation": evaluation["recommendation"] if evaluation else None,
            "work_mode": cleaning["work_mode"] if cleaning else None,
            "easy_apply": str(row["easy_apply"] or ""),
            "years_required": str(row["years_required"] or ""),
            "has_letter": bool((row["letter_path"] or "").strip()) or bool(artifacts),
            "fetched_at": str(row["fetched_at"] or ""),
            "last_seen_at": str(row["last_seen_at"] or ""),
            "updated_at": str(row["updated_at"] or ""),
            "description": str(row["description"] or ""),
            "match_reason": str(row["match_reason"] or ""),
            "letter_path": str(row["letter_path"] or ""),
            "required_languages": str(row["required_languages"] or ""),
            "language_levels": str(row["language_levels"] or ""),
            "times_seen": int(row["times_seen"] or 1),
            "evaluated_at": str(row["evaluated_at"] or ""),
            "duplicate_of": str(row["duplicate_of"] or ""),
            "cleaning": cleaning,
            "evaluation": evaluation,
            "artifacts": artifacts,
        }

    def update_status(self, job_identifier: str, new_status: str) -> dict[str, Any]:
        ident = (job_identifier or "").strip()
        if not ident:
            raise NotFoundError("JOB_NOT_FOUND", "Job identifier is required.")
        now = _utc_now_iso()
        with closing(self._open()) as conn:
            row = None
            if ident.isdigit():
                row = conn.execute("SELECT id FROM jobs WHERE id = ?", (int(ident),)).fetchone()
            if row is None:
                row = conn.execute("SELECT id FROM jobs WHERE job_id = ? LIMIT 1", (ident,)).fetchone()
            if row is None:
                raise NotFoundError("JOB_NOT_FOUND", f"Job '{ident}' was not found.")
            conn.execute(
                "UPDATE jobs SET status = ?, updated_at = ? WHERE id = ?",
                (new_status.upper(), now, int(row["id"])),
            )
            conn.commit()
        return self.get_job(str(row["id"]))

    def _candidate_header(self) -> dict[str, str]:
        try:
            from layers.agentic.config import load_agentic_config
            from layers.agentic.grounding import extract_candidate_contact
            from layers.scoring.profile import load_profile

            if self.app_config is not None:
                acfg = load_agentic_config(self.app_config.agentic_path, app_config=self.app_config)
                profile = load_profile(self.app_config.profile_path)
                cv_raw_paths = [
                    p
                    for p in [*(self.app_config.cv_paths or {}).values(), self.app_config.cv_path]
                    if p
                ]
                c = extract_candidate_contact(
                    profile, cv_raw_paths, overrides=acfg.motivation_letter.contact
                )
                return {
                    "full_name": c.full_name,
                    "phone": c.phone,
                    "email": c.email,
                    "location": c.location,
                    "linkedin": c.linkedin,
                    "github": c.github,
                }
        except Exception:
            pass
        return {
            "full_name": "Candidate",
            "phone": "",
            "email": "",
            "location": "France",
            "linkedin": "",
            "github": "",
        }

    def _resolve_letter_path(self, job: dict[str, Any]) -> Optional[Path]:
        def _existing_path(raw: str) -> Optional[Path]:
            cleaned = (raw or "").strip()
            if not cleaned:
                return None
            p = Path(cleaned)
            if p.is_file():
                return p
            if not p.is_absolute():
                alt = self.db_path.parent.parent / p
                if alt.is_file():
                    return alt
            return None

        for art in job.get("artifacts") or []:
            found = _existing_path(str(art.get("file_path") or ""))
            if found is not None:
                return found
        return _existing_path(str(job.get("letter_path") or ""))

    def get_letter(self, job_identifier: str) -> dict[str, Any]:
        job = self.get_job(job_identifier)
        header = self._candidate_header()
        lang = "fr" if str(job.get("language") or "").lower().startswith("fr") else "en"
        is_fr = lang == "fr"
        date_fallback = (
            f"{header['location']}, {datetime.now().strftime('%d/%m/%Y')}"
            if header.get("location")
            else datetime.now().strftime("%B %d, %Y")
        )
        default_team = "À l'attention de l'équipe recrutement" if is_fr else "Hiring Team"
        letter_path = self._resolve_letter_path(job)

        if letter_path is None:
            return {
                "exists": False,
                "filename": "",
                "file_path": "",
                "language": lang,
                "header": header,
                "recipient": {
                    "company": job.get("company") or "",
                    "team": default_team,
                    "location": job.get("location") or "France",
                },
                "date_line": date_fallback,
                "subject": f"{job.get('title') or ''} – {job.get('company') or ''}".strip(" –"),
                "paragraphs": [],
                "updated_at": job.get("updated_at") or "",
            }

        subject = ""
        date_line = date_fallback
        rec_company = job.get("company") or ""
        rec_team = default_team
        rec_location = job.get("location") or "France"
        paragraphs: list[str] = []

        if letter_path.suffix.lower() == ".docx":
            try:
                from docx import Document

                doc = Document(str(letter_path))
                raw_lines = [p.text.strip() for p in doc.paragraphs if p.text and p.text.strip()]
                # Identify subject & body cleanly from our table-free executive template
                subj_idx = -1
                for i, ln in enumerate(raw_lines):
                    low = ln.lower()
                    if low.startswith("subject:") or low.startswith("objet :") or low.startswith("objet:"):
                        subj_idx = i
                        subject = ln.split(":", 1)[1].strip()
                        break
                    if "\t" in ln and i <= 5:
                        left, _, right = ln.partition("\t")
                        if left.strip():
                            rec_company = left.strip()
                        if right.strip():
                            date_line = right.strip()
                if subj_idx >= 0:
                    if subj_idx >= 2 and "\t" not in raw_lines[subj_idx - 1]:
                        rec_location = raw_lines[subj_idx - 1]
                    if subj_idx >= 3 and "\t" not in raw_lines[subj_idx - 2]:
                        rec_team = raw_lines[subj_idx - 2]
                    paragraphs = raw_lines[subj_idx + 1 :]
                else:
                    paragraphs = raw_lines
            except Exception:
                paragraphs = []
        else:
            try:
                text = letter_path.read_text(encoding="utf-8", errors="replace")
                paragraphs = [blk.strip() for blk in text.split("\n\n") if blk.strip()]
            except OSError:
                paragraphs = []

        return {
            "exists": True,
            "filename": letter_path.name,
            "file_path": str(letter_path),
            "language": lang,
            "header": header,
            "recipient": {
                "company": rec_company,
                "team": rec_team,
                "location": rec_location,
            },
            "date_line": date_line,
            "subject": subject or f"{job.get('title') or ''} – {job.get('company') or ''}".strip(" –"),
            "paragraphs": paragraphs,
            "updated_at": datetime.fromtimestamp(letter_path.stat().st_mtime, tz=timezone.utc)
            .replace(microsecond=0)
            .isoformat(),
        }

    def save_letter(self, job_identifier: str, payload: dict[str, Any]) -> dict[str, Any]:
        from layers.agentic.config import LetterStylingConfig, load_agentic_config
        from layers.agentic.models import CandidateContact, LetterDraft
        from layers.agentic.renderers.filenames import build_letter_filename
        from layers.agentic.renderers.word_letter import WordLetterRenderer

        job = self.get_job(job_identifier)
        header = self._candidate_header()
        lang = str(payload.get("language") or job.get("language") or "en").lower()
        lang = "fr" if lang.startswith("fr") else "en"

        raw_paras = [str(p).strip() for p in (payload.get("paragraphs") or []) if str(p).strip()]
        if not raw_paras:
            raise BadRequestError("EMPTY_LETTER", "Motivation letter body cannot be empty.", status_code=422)

        # Strip candidate name if already appended as final standalone line
        full_name = header.get("full_name") or ""
        if len(raw_paras) >= 2 and full_name and raw_paras[-1].lower() == full_name.lower():
            raw_paras = raw_paras[:-1]

        salutation = raw_paras[0] if len(raw_paras) >= 2 else ("Madame, Monsieur," if lang == "fr" else "Dear Hiring Team,")
        sign_off = (
            raw_paras[-1]
            if len(raw_paras) >= 3
            else ("Cordialement," if lang == "fr" else "Best regards,")
        )
        middle = raw_paras[1:-1] if len(raw_paras) >= 3 else (raw_paras[1:] if len(raw_paras) == 2 else raw_paras)
        opening = middle[0] if middle else ""
        body_paragraphs = middle[1:-1] if len(middle) >= 3 else (middle[1:] if len(middle) == 2 else [])
        closing_para = middle[-1] if len(middle) >= 3 else ""

        draft = LetterDraft(
            subject=str(payload.get("subject") or job.get("title") or "").strip(),
            salutation=salutation,
            opening=opening,
            body_paragraphs=body_paragraphs,
            closing=closing_para,
            sign_off=sign_off,
        )
        contact = CandidateContact(
            full_name=header.get("full_name", ""),
            email=header.get("email", ""),
            phone=header.get("phone", ""),
            location=header.get("location", ""),
            linkedin=header.get("linkedin", ""),
            github=header.get("github", ""),
        )
        job_offer = JobOffer(
            job_id=job["job_id"],
            source=job["source"],
            title=job["title"],
            company=str(payload.get("recipient_company") or job["company"] or "").strip(),
            location=str(payload.get("recipient_location") or job["location"] or "").strip(),
            contract_type=job["contract_type"],
            posted_date=job["posted_date"],
            url=job["url"],
            description=job["description"],
            language=lang,
            fetched_at=job.get("fetched_at") or _utc_now_iso(),
            content_hash="",
        )

        styling = LetterStylingConfig()
        output_dir = Path("data/letters")
        if self.app_config is not None:
            try:
                acfg = load_agentic_config(self.app_config.agentic_path, app_config=self.app_config)
                styling = acfg.motivation_letter.styling
                output_dir = Path(acfg.motivation_letter.output_dir)
            except Exception:
                pass

        existing_path = self._resolve_letter_path(job)
        if existing_path and existing_path.suffix.lower() == ".docx":
            if existing_path.name.lower().endswith(".pending.docx"):
                canonical_name = existing_path.name[: -len(".pending.docx")] + ".docx"
                target_path = existing_path.with_name(canonical_name)
            else:
                target_path = existing_path
        else:
            output_dir.mkdir(parents=True, exist_ok=True)
            target_path = output_dir / build_letter_filename(
                job_offer.company, job_offer.title, language=lang
            )

        renderer = WordLetterRenderer(styling)
        try:
            saved_path, metrics = renderer.render(
                draft,
                contact,
                job_offer,
                target_path,
                target_language=lang,
                allow_pending_fallback=False,
            )
        except PermissionError as exc:
            raise BadRequestError(
                "FILE_LOCKED",
                f"'{target_path.name}' is currently open in Word. Close it in Word and click Save .docx again.",
                status_code=409,
            ) from exc

        # Clean up any leftover .pending.docx created by older saves
        pending_path = saved_path.parent / f"{saved_path.stem}.pending.docx"
        if pending_path != saved_path and pending_path.exists():
            try:
                pending_path.unlink(missing_ok=True)
            except OSError:
                pass

        now = _utc_now_iso()
        with closing(self._open()) as conn:
            conn.execute(
                "DELETE FROM agent_artifacts WHERE job_url = ? AND artifact_type = 'motivation_letter' AND LOWER(file_path) LIKE '%.pending.docx'",
                (job["url"],),
            )
            conn.execute(
                "UPDATE jobs SET letter_path = ?, status = CASE WHEN status IN ('SHORTLISTED','SCORED','CLEANED','NEW') THEN 'DRAFTED' ELSE status END, updated_at = ? WHERE id = ?",
                (str(saved_path), now, int(job["id"])),
            )
            conn.execute(
                """
                INSERT INTO agent_artifacts (
                    job_url, artifact_type, file_path, language, provider, model,
                    word_count, estimated_pages, revisions, grounding_warnings_json, created_at
                ) VALUES (?, 'motivation_letter', ?, ?, 'manual_edit', 'word_editor', ?, ?, 0, '[]', ?)
                """,
                (
                    job["url"],
                    str(saved_path),
                    lang,
                    draft.word_count(),
                    metrics.estimated_pages,
                    now,
                ),
            )
            conn.commit()
        return self.get_letter(str(job["id"]))

    def get_letter_download_path(self, job_identifier: str) -> Path:
        job = self.get_job(job_identifier)
        path = self._resolve_letter_path(job)
        if path is None:
            raise NotFoundError("LETTER_NOT_FOUND", "No motivation letter file exists for this job yet.")
        return path
