---
description: Session continuity and handoff rules for Agentic Job OS
---

# Session Continuity Rules

The user occasionally loses internet connectivity and continues work the next day in a new session. Follow these rules in every session in this workspace:

1. **On session start / resume:** Read `PROJECT_STATE.md` at the repository root before proposing or making major changes, so you have exact context on architecture, completed work, decisions, and next steps.
2. **Keep `PROJECT_STATE.md` up to date:** Whenever you finish a meaningful feature, fix, refactor, or milestone (and before ending a multi-step turn), update `PROJECT_STATE.md` with what was completed, any new decisions/gotchas, current test status, and the next concrete steps.
3. **Preserve safety & durability:** Keep `python -m pytest -q` green after changes, make changes in small coherent steps, and avoid leaving broken half-finished edits across turns.
4. **Respect user preferences:** Keep `storage.export_tracker: false` in `config.yaml` (CSV/XLSX exports are opt-in via `--export-tracker`). Always preserve Windows SQLite handle safety (`with storage.session():`).
