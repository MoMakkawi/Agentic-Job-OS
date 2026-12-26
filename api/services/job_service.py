"""Read-only job opportunities query service over existing `data/jobs.db` tables."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any, Optional

from api.exceptions.errors import NotFoundError

_SORT_COLUMNS: dict[str, str] = {
    "match_score": "COALESCE(j.match_score, -1)",
    "fetched_at": "j.fetched_at",
    "posted_date": "j.posted_date",
    "updated_at": "j.updated_at",
    "company": "LOWER(j.company)",
    "title": "LOWER(j.title)",
    "status": "j.status",
    "id": "j.id",
}


def _jload(raw: Any, fallback: Any) -> Any:
    if not raw:
        return fallback
    try:
        return json.loads(raw)
    except Exception:
        return fallback


class JobQueryService:
    """Parameterized read-only queries across `jobs`, `job_cleaning`, `job_evaluations`, `agent_artifacts`."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)

    def _open(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 5000")
        return conn

    def list_jobs(
        self,
        *,
        status: Optional[str] = None,
        source: Optional[str] = None,
        company: Optional[str] = None,
        location: Optional[str] = None,
        contract_type: Optional[str] = None,
        language: Optional[str] = None,
        tier: Optional[str] = None,
        work_mode: Optional[str] = None,
        min_score: Optional[int] = None,
        max_score: Optional[int] = None,
        has_letter: Optional[bool] = None,
        q: Optional[str] = None,
        sort_by: str = "match_score",
        sort_order: str = "desc",
        limit: int = 25,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        clauses: list[str] = []
        params: list[Any] = []

        if status:
            statuses = [s.strip().upper() for s in status.split(",") if s.strip()]
            if statuses:
                placeholders = ",".join("?" for _ in statuses)
                clauses.append(f"j.status IN ({placeholders})")
                params.extend(statuses)
        if source:
            clauses.append("LOWER(j.source) = ?")
            params.append(source.strip().lower())
        if company:
            clauses.append("LOWER(j.company) LIKE ?")
            params.append(f"%{company.strip().lower()}%")
        if location:
            clauses.append("LOWER(j.location) LIKE ?")
            params.append(f"%{location.strip().lower()}%")
        if contract_type:
            clauses.append("LOWER(j.contract_type) LIKE ?")
            params.append(f"%{contract_type.strip().lower()}%")
        if language:
            clauses.append("LOWER(j.language) LIKE ?")
            params.append(f"{language.strip().lower()}%")
        if tier:
            tiers = [t.strip().upper() for t in tier.split(",") if t.strip()]
            if tiers:
                placeholders = ",".join("?" for _ in tiers)
                clauses.append(f"UPPER(COALESCE(e.tier, '')) IN ({placeholders})")
                params.extend(tiers)
        if work_mode:
            clauses.append("LOWER(COALESCE(c.work_mode, '')) = ?")
            params.append(work_mode.strip().lower())
        if min_score is not None:
            clauses.append("j.match_score IS NOT NULL AND j.match_score >= ?")
            params.append(int(min_score))
        if max_score is not None:
            clauses.append("j.match_score IS NOT NULL AND j.match_score <= ?")
            params.append(int(max_score))
        if has_letter is True:
            clauses.append("TRIM(COALESCE(j.letter_path, '')) != ''")
        elif has_letter is False:
            clauses.append("TRIM(COALESCE(j.letter_path, '')) = ''")
        if q:
            like = f"%{q.strip().lower()}%"
            clauses.append(
                "(LOWER(j.title) LIKE ? OR LOWER(j.company) LIKE ? OR LOWER(j.description) LIKE ? OR LOWER(j.location) LIKE ?)"
            )
            params.extend([like, like, like, like])

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sort_expr = _SORT_COLUMNS.get(sort_by.strip().lower(), _SORT_COLUMNS["match_score"])
        direction = "ASC" if sort_order.strip().lower() == "asc" else "DESC"

        sql_base = f"""
            FROM jobs j
            LEFT JOIN job_evaluations e ON e.url = j.url
            LEFT JOIN job_cleaning c ON c.url = j.url
            {where}
        """

        with closing(self._open()) as conn:
            total_row = conn.execute(f"SELECT COUNT(*) AS cnt {sql_base}", params).fetchone()
            total = int(total_row["cnt"]) if total_row else 0
            rows = conn.execute(
                f"""
                SELECT
                    j.id, j.job_id, j.source, j.title, j.company, j.location,
                    j.contract_type, j.posted_date, j.url, j.language, j.status,
                    j.match_score, j.easy_apply, j.years_required, j.letter_path,
                    j.fetched_at, j.last_seen_at, j.updated_at,
                    e.tier, e.recommendation, c.work_mode
                {sql_base}
                ORDER BY {sort_expr} {direction}, j.id DESC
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
                "has_letter": bool((r["letter_path"] or "").strip()),
                "fetched_at": str(r["fetched_at"] or ""),
                "last_seen_at": str(r["last_seen_at"] or ""),
                "updated_at": str(r["updated_at"] or ""),
            }
            for r in rows
        ]
        return items, total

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
