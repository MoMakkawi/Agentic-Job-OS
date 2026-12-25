"""Auto-discovered per-company career-site scrapers.

Adding a new company takes ONE file here (zero registry or CLI edits needed):
1. Shared platform (e.g. Eightfold, Phenom, Workday): subclass the adapter in
   `scrapers/companies/adapters/` and set `meta = CompanyMeta(...)`.
2. Custom bespoke site: subclass `BaseCompanyScraper` directly and implement
   `iter_listings(...)` (plus `fetch_detail(...)` if details live on a separate URL).

Run `python main.py --list-companies` to verify discovery.
"""
