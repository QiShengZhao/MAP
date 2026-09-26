# Commerce DB Domain Names Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use test-driven-development. The user explicitly requires direct edits in current `main`; no worktree or commit while the split is incomplete.

**Goal:** Commerce service imports of Catalog, Order, Support and ERP logical DB names no longer depend on `thor_platform.db_bindings`.

**Architecture:** `MAPstore/core/db_bindings.py` owns four stable string names with no Thor import. Existing `thor_platform.db.session_for/get_db_for` consumes string values, so switching the imports is behavior-preserving. Keep callers of the mixed `TABLE_DB`, `tables_of`, `PLATFORM`, `AGENT_CONTROL` registry unchanged until their table ownership and migration baselines are split; this plan does not create a second mixed registry.

**Tech Stack:** Python 3.12, pytest, AST ownership test, existing service integration suites.

---

### Task 1: Own pure Commerce domain names

**Files:** Create `MAPstore/core/db_bindings.py`, `MAPstore/tests/test_commerce_db_domain_names.py`; modify Commerce service files with exact single-domain imports.

- [x] Write test first: import Commerce module, assert `CATALOG/ORDER/SUPPORT/ERP` equal their current stable string values; AST source has no `thor`/`thor_platform` import; scan `MAPstore/services/**/*.py` and `MAPstore/backend/platform_services/**/*.py` for a `from thor_platform.db_bindings import` whose imported names are only these four domain constants and fail if found.
- [x] Ran `.venv/bin/python -m pytest -q MAPstore/tests/test_commerce_db_domain_names.py --disable-warnings`; 2 failed because module absent and old imports present.
- [x] Implemented four constants only and mechanically rewrote exact single-domain imports to `from MAPstore.core.db_bindings import ...`, plus two indented imports. Did not modify multi-name imports containing `TABLE_DB`, `PLATFORM` or `tables_of`, DB router or physical URLs.
- [x] Re-ran the new test and selected Catalog/Order/ERP/Support tests; combined identity, gateway, support, deployment, SEO and refund suite passed 141 tests (3049 warnings). Image COPY test failed first, then passed after adding `db_bindings.py` to Commerce Dockerfile.

### Task 2: Record remaining boundary debt

**Files:** Modify root `README.md`, `MAPstore/README.md`, `thor/docs/app-separation/{findings,progress,task_plan}.md`.

- [x] Documented the four Commerce-owned names and mixed root routing/table registry still pending. Strict AST/artifact scans exit 1 at 721/76, `git diff --check` exits 0; no claim of full runtime or schema separation.
