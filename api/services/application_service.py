"""Read-only application pipeline service (never submits applications automatically)."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any, Optional

from api.exceptions.errors import NotFoundError

_PIPELINE_JOB_STATUSES = ("SHORTLISTED", "DRAFTED", "APPLIED")


def _jload(raw: Any, fallback: Any) -> Any:
    if not raw:
        return fallback
    try:
        return json.loads(raw)
    except Exception:
        return fallback


class ApplicationQueryService:
    """Combines job pipeline rows (SHORTLISTED/DRAFTED/APPLIED) with outreach draft records."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)

    def _open(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 5000")
        return conn

    def list_applications(
        self,
        *,
        kind: Optional[str] = None,
        status: Optional[str] = None,
        company: Optional[str] = None,
        tier: Optional[str] = None,
        limit: int = 25,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        want_jobs = kind in (None, "", "job")
        want_outreach = kind in (None, "", "outreach_draft")
        comp_filter = (company or "").strip().lower()
        status_filter = (status or "").strip().upper()
        tier_filter = (tier or "").strip().upper()

        items: list[dict[str, Any]] = []
        with closing(self._open()) as conn:
            if want_jobs:
                art_counts = {
                    str(r["job_url"]): int(r["cnt"])
                    for r in conn.execute(
                        "SELECT job_url, COUNT(*) AS cnt FROM agent_artifacts GROUP BY job_url"
                    ).fetchall()
                }
                placeholders = ",".join("?" for _ in _PIPELINE_JOB_STATUSES)
                rows = conn.execute(
                    f"""
                    SELECT
                        j.id, j.source, j.title, j.company, j.url, j.language,
                        j.status, j.match_score, j.letter_path, j.updated_at,
                        e.tier
                    FROM jobs j
                    LEFT JOIN job_evaluations e ON e.url = j.url
                    WHERE j.status IN ({placeholders})
                    """,
                    _PIPELINE_JOB_STATUSES,
                ).fetchall()
                for r in rows:
                    row_status = str(r["status"] or "")
                    row_company = str(r["company"] or "")
                    row_tier = str(r["tier"] or "") if r["tier"] else None
                    if status_filter and row_status.upper() != status_filter:
                        continue
                    if comp_filter and comp_filter not in row_company.lower():
                        continue
                    if tier_filter and (row_tier or "").upper() != tier_filter:
                        continue
                    url = str(r["url"] or "")
                    items.append(
                        {
                            "application_id": f"job:{r['id']}",
                            "kind": "job",
                            "status": row_status,
                            "company": row_company,
                            "role_title": str(r["title"] or ""),
                            "source": str(r["source"] or ""),
                            "source_url": url,
                            "language": str(r["language"] or ""),
                            "match_score": r["match_score"],
                            "tier": row_tier,
                            "artifact_count": art_counts.get(url, 0),
                            "letter_path": str(r["letter_path"]) if r["letter_path"] else None,
                            "draft_ref": None,
                            "updated_at": str(r["updated_at"] or ""),
                        }
                    )

            if want_outreach and not tier_filter:
                out_rows = conn.execute(
                    "SELECT * FROM outreach_ledger ORDER BY drafted_at DESC, id DESC"
                ).fetchall()
                for r in out_rows:
                    row_company = str(r["company"] or "")
                    if status_filter and status_filter != "DRAFTED":
                        continue
                    if comp_filter and comp_filter not in row_company.lower():
                        continue
                    items.append(
                        {
                            "application_id": f"outreach:{r['id']}",
                            "kind": "outreach_draft",
                            "status": "DRAFTED",
                            "company": row_company,
                            "role_title": str(r["target_role"] or ""),
                            "source": f"outreach:{r['provider'] or 'draft'}",
                            "source_url": str(r["source_url"] or ""),
                            "language": str(r["language"] or ""),
                            "match_score": None,
                            "tier": None,
                            "artifact_count": 0,
                            "letter_path": None,
                            "draft_ref": str(r["draft_ref"]) if r["draft_ref"] else None,
                            "updated_at": str(r["drafted_at"] or ""),
                        }
                    )

        items.sort(key=lambda x: x.get("updated_at") or "", reverse=True)
        total = len(items)
        return items[offset : offset + max(1, int(limit))], total

    def get_application(self, application_id: str) -> dict[str, Any]:
        ident = (application_id or "").strip()
        if ":" not in ident:
            raise NotFoundError(
                "APPLICATION_NOT_FOUND",
                f"Application '{ident}' was not found. Use 'job:<id>' or 'outreach:<id>'.",
            )
        prefix, _, raw_id = ident.partition(":")
        if not raw_id.isdigit():
            raise NotFoundError("APPLICATION_NOT_FOUND", f"Application '{ident}' was not found.")
        row_id = int(raw_id)

        with closing(self._open()) as conn:
            if prefix == "job":
                row = conn.execute(
                    """
                    SELECT j.*, e.tier
                    FROM jobs j
                    LEFT JOIN job_evaluations e ON e.url = j.url
                    WHERE j.id = ?
                    """,
                    (row_id,),
                ).fetchone()
                if row is None or str(row["status"]) not in _PIPELINE_JOB_STATUSES:
                    raise NotFoundError("APPLICATION_NOT_FOUND", f"Application '{ident}' was not found.")
                url = str(row["url"] or "")
                art_rows = conn.execute(
                    "SELECT * FROM agent_artifacts WHERE job_url = ? ORDER BY id DESC",
                    (url,),
                ).fetchall()
                artifacts = [
                    {
                        "id": int(a["id"]),
                        "artifact_type": str(a["artifact_type"]),
                        "file_path": str(a["file_path"]),
                        "language": str(a["language"] or ""),
                        "provider": str(a["provider"] or ""),
                        "model": str(a["model"] or ""),
                        "word_count": int(a["word_count"] or 0),
                        "estimated_pages": int(a["estimated_pages"] or 1),
                        "created_at": str(a["created_at"] or ""),
                    }
                    for a in art_rows
                ]
                return {
                    "application_id": f"job:{row['id']}",
                    "kind": "job",
                    "status": str(row["status"]),
                    "company": str(row["company"] or ""),
                    "role_title": str(row["title"] or ""),
                    "source": str(row["source"] or ""),
                    "source_url": url,
                    "language": str(row["language"] or ""),
                    "match_score": row["match_score"],
                    "tier": str(row["tier"]) if row["tier"] else None,
                    "artifact_count": len(artifacts),
                    "letter_path": str(row["letter_path"]) if row["letter_path"] else None,
                    "draft_ref": None,
                    "updated_at": str(row["updated_at"] or ""),
                    "location": str(row["location"] or ""),
                    "contract_type": str(row["contract_type"] or ""),
                    "match_reason": str(row["match_reason"] or ""),
                    "artifacts": artifacts,
                }

            if prefix == "outreach":
                row = conn.execute(
                    "SELECT * FROM outreach_ledger WHERE id = ?", (row_id,)
                ).fetchone()
                if row is None:
                    raise NotFoundError("APPLICATION_NOT_FOUND", f"Application '{ident}' was not found.")
                return {
                    "application_id": f"outreach:{row['id']}",
                    "kind": "outreach_draft",
                    "status": "DRAFTED",
                    "company": str(row["company"] or ""),
                    "role_title": str(row["target_role"] or ""),
                    "source": f"outreach:{row['provider'] or 'draft'}",
                    "source_url": str(row["source_url"] or ""),
                    "language": str(row["language"] or ""),
                    "match_score": None,
                    "tier": None,
                    "artifact_count": 0,
                    "letter_path": None,
                    "draft_ref": str(row["draft_ref"]) if row["draft_ref"] else None,
                    "updated_at": str(row["drafted_at"] or ""),
                    "recipient_email": str(row["recipient_email"] or ""),
                    "subject": str(row["subject"] or ""),
                    "hook": str(row["hook"] or ""),
                    "provider": str(row["provider"] or ""),
                    "account_alias": str(row["account_alias"] or ""),
                    "word_count": int(row["word_count"] or 0),
                    "artifacts": [],
                }

        raise NotFoundError("APPLICATION_NOT_FOUND", f"Application '{ident}' was not found.")
