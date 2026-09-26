# Commerce Refund Ledger Ownership Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use test-driven-development and execute each checked step in order. The user explicitly requested work in the current `main` checkout; do not create a worktree or commit the still-incomplete overall split.

**Goal:** Move the read-only refund-tax ledger from Thor into Commerce and require a distinct, Order-targeted read credential, with no platform DB fallback.

**Architecture:** A Commerce-owned CLI (`MAPstore.scripts.refund_tax_ledger`) validates a dedicated read URL against the Order runtime target, queries only explicit `orders` columns in a read-only transaction, and keeps the historical missing-tax-record logic. It rejects mixed currencies within a country rather than publishing an invalid sum. No Thor package is imported by the new CLI.

**Tech Stack:** Python 3.12, SQLAlchemy async, PostgreSQL/asyncpg, pytest with SQLite query-fixture coverage, shell CLI.

---

### Task 1: Ownership and target credentials

**Files:** `MAPstore/tests/test_refund_tax_ledger_owner.py`, `MAPstore/scripts/refund_tax_ledger.py`, `thor/scripts/refund_tax_ledger.py`

- [x] Write failing tests asserting the Commerce module is importable, the Thor CLI is absent, no `thor`/`thor_platform` imports occur, and `ledger_database_url()` raises `RefundLedgerError` when either `ORDER_DATABASE_URL` or `COMMERCE_REFUND_LEDGER_DATABASE_URL` is empty, malformed, points at a different host/database, or is the same credential as runtime Order.
- [x] Run `.venv/bin/python -m pytest -q MAPstore/tests/test_refund_tax_ledger_owner.py` and record expected failure (9 failed: new module missing).
- [x] Add the Commerce module and remove the Thor CLI; make `ledger_database_url()` validate `postgresql+asyncpg` URLs, same Order host/port/database and a distinct ledger username; reject the platform `DATABASE_URL` physical target when configured. Error messages must not include URL/secret text.
- [x] Re-run ownership and URL tests; all 9 passed.

### Task 2: Read-only query and accounting contract

**Files:** `MAPstore/scripts/refund_tax_ledger.py`, `MAPstore/tests/test_refund_tax_ledger_owner.py`, `backend/tests/test_refund_money_safety.py`

- [x] Add failing SQLite-backed query tests with a minimal `orders` table: only refundable statuses and positive `refunded_cents` are returned, date window and limit are bounded, address JSON is parsed, and `refunded_tax_cents=0` remains an unrecorded historical fact. Add a failing pure-function test showing two currencies in one country must not be summed.
- [x] Run the focused tests; 2 failed as expected on missing `_collect_from_connection()`/`summarize()`.
- [x] Implement one explicit SELECT over `orders` via a caller-provided async connection, with bound parameters and no ORM/Base import. In production create an engine from `ledger_database_url()`, start a PostgreSQL `READ ONLY` transaction, query, roll back and dispose. Keep `summarize()`/`missing_tax_record()` behavior for a single currency, but raise `RefundLedgerError` on mixed currencies. Update the existing money-safety test import to `MAPstore.scripts.refund_tax_ledger`.
- [x] Re-run focused tests; 11 passed after query implementation.

### Task 3: CLI and truthful documentation

**Files:** `.env.example`, `MAPstore/.env.example`, `README.md`, `MAPstore/README.md`, `thor/docs/app-separation/{task_plan,findings,progress}.md`

- [x] Add a failing CLI/help contract test for `python -m MAPstore.scripts.refund_tax_ledger --help`; test invalid date/limit arguments and missing credentials fail before any DB connect, without exposing secret values. Three CLI/report tests failed first as expected.
- [x] Implement CLI args `--since`, `--until`, `--limit`, `--json`, preserving historic per-order fields and missing-tax warnings. Environment templates mention dedicated read URL with blank value, never contain a live secret. The Order image carries the module but does not schedule it.
- [x] Update both READMEs and progress: the CLI is Commerce-owned, but no real PostgreSQL read-only role or production report has been validated. Preserve historical migration docs as history; update only active command references.
- [x] Run focused tests, money-safety refund suite, AST/artifact strict scans (record remaining failures), `git diff --check`; verify no commit/push while full split remains unfinished. With the repository-required `-o asyncio_mode=auto`, the combined suite is 48 passed; strict scans still fail at 780/77.
