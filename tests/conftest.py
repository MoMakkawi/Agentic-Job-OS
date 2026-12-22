"""Shared pytest helpers and factories."""

from __future__ import annotations

from core.dedup import compute_content_hash
from core.models import JobOffer


def make_job(
    url: str = "https://www.jobteaser.com/fr/job-offers/11111111-1111-1111-1111-111111111111-product-manager",
    title: str = "Junior Product Manager",
    company: str = "Acme Corp",
    location: str = "Paris, France",
    contract_type: str = "CDI",
    description: str = (
        "We are looking for a Junior Product Manager to join our product team in Paris. "
        "You will work with engineering, manage the backlog, write user stories, and run SQL analyses."
    ),
    job_id: str = "11111111-1111-1111-1111-111111111111",
    language: str = "en",
) -> JobOffer:
    return JobOffer(
        job_id=job_id,
        source="jobteaser",
        title=title,
        company=company,
        location=location,
        contract_type=contract_type,
        posted_date="2026-12-15",
        url=url,
        description=description,
        language=language,
        fetched_at="2026-12-20T12:00:00+00:00",
        content_hash=compute_content_hash(description),
    )
