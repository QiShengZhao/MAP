# Thor Root Chat Contract Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make the existing Thor chat create an application-scoped root Run through the real API, show durable delegation/wait state truthfully, and build into Thor-owned static paths.

**Architecture:** The backend alone selects the `sim/prod` application environment from `THOR_AGENT_ENV`; the client receives a tenant-scoped active-application list and sends the chosen `application_id`. Session switching resets stale Run state, SSE renders durable delegation events, and Vite outputs only under `thor/`.

**Tech Stack:** FastAPI, SQLAlchemy async, pytest/Python 3.12, React 18, TypeScript, Vite 5, Node's built-in test runner.

---

### Task 1: Align registration and execution environment

**Files:** Test `backend/tests/test_run_creation.py`; modify `thor/api/routes_run.py`, `thor/platform/api/routes_ws.py`, `thor/execution/run_creation.py`, `README.md`.

**Exact red/green edits:** In the root-facts test, set `settings.ENV = "dev"` and `settings.THOR_AGENT_ENV = "sim"` with `monkeypatch`, then assert `invocation.environment == "sim"`. In each route test use the same divergent settings and assert the captured resolver tuple is `("app-root", tenant_id, "sim")`. The production replacements are limited to `env=settings.THOR_AGENT_ENV` at both resolver calls and `environment=settings.THOR_AGENT_ENV` at root Invocation creation. This deliberately leaves general service-mode checks on `settings.ENV` unchanged.

**Verification commands:** `.venv/bin/python -m pytest -q backend/tests/test_run_creation.py -k 'atomically_creates_consistent_root_facts or websocket_message_handler_delegates_to_shared_service or http_message_route_delegates_to_same_shared_service'` before and after the production edit; then `.venv/bin/python -m pytest -q backend/tests/test_run_creation.py`. Record actual failure/skip reasons rather than interpreting an import failure as red.

- [x] Add two failing route assertions: with `settings.ENV="dev"` and `settings.THOR_AGENT_ENV="sim"`, HTTP and WS call the injected `resolve_active_application` with `env="sim"`; keep the existing tenant/application assertions.
- [x] Run Python 3.12 pytest with `-o asyncio_mode=auto` (required by current fixtures); confirmed expected `dev != sim` assertion failed.
- [x] Change only the control-plane lookup env at the two call sites to `settings.THOR_AGENT_ENV`; change root Invocation `environment` to the same value. Keep `ENV` for service hardening, not app registration.
- [x] Re-run the focused `test_run_creation.py` suite: 24 passed. Full root/child environment lineage still needs separate end-to-end verification.
- [ ] Update root `README.md` with the runtime/registration env distinction; verify the staged test/code and README change together.

### Task 2: Give the chat an active application list

**Files:** Test `backend/tests/test_chat_application_api.py` (new); modify `thor/api/routes_run.py`, `README.md`.

**Exact red/green shape:** Add `GET /v1/applications` to the existing `/v1` router. The route takes `auth=Depends(get_auth)`, opens `db_mod.tenant_session_for(AGENT_CONTROL, auth.tenant_id)`, and calls `ControlPlaneRegistry(control_db).list_applications(tenant_id=auth.tenant_id, env=settings.THOR_AGENT_ENV)`. Its only successful response is `{"applications": [{"application_id": view.application_id, "name": view.name} for view in views if view.status == "active"]}`; a registry/DB exception is allowed to propagate as a non-2xx response. The test first requests the absent route (expected 404), then uses registered active/inactive/wrong-scope rows, plus a monkeypatched failing registry for the fail-closed case.

- [x] Add authenticated API tests for active caller-scope list and registry failure.
- [x] Ran the list test and confirmed 404 because the route was absent.
- [x] Add a thin endpoint using `tenant_session_for(AGENT_CONTROL, auth.tenant_id)` and `ControlPlaneRegistry.list_applications`; filter active rows and return the minimal DTO. Do not trust tenant/env query parameters from the browser.
- [x] Re-ran the new tests (2 passed), focused backend suite (33 passed), and static entries (7 passed); root `README.md` updated. Full control-plane suite remains to be run.

### Task 3: Send the selected application from the existing client

**Files:** Test `thor/webfront/scripts/chat-contract-smoke.mjs` (new); modify `thor/webfront/packages/shared/src/api/endpoints.ts`, `thor/webfront/packages/shared/src/types.ts`, `thor/webfront/apps/client/src/pages/ChatPage.tsx`, `thor/webfront/apps/client/src/chat/SessionList.tsx`, `thor/webfront/apps/client/src/i18n/en.ts`, `thor/webfront/apps/client/src/i18n/zh-CN.ts`, `README.md`.

**Exact red/green shape:** Add `application_id` to the session DTO in `thor/platform/api/routes_workspace.py` after a failing assertion in `backend/tests/test_api_auth.py`. Add a pure `chooseApplicationId(currentId, applications)` helper that keeps an ID only when present in the server's active list, otherwise chooses the first valid ID or `null`; a Node smoke test transpiles that TS helper with local `esbuild` and asserts stale/empty behavior. In the UI, `useQuery({queryKey:["chat-applications"],queryFn:()=>user.listApplications()})` supplies an accessible labelled select; `sendMessage` requires `application_id` and must not run while catalog loading/error/empty. An application change or workspace change resets the current Session and Run, and `SessionList` displays only sessions with matching `application_id`. This prevents a session from one app being submitted to another app.

**Adjacent build blocker found during verification:** `LoginPage.tsx` calls the existing four-argument `register(email,password,tenantName,code)` with only three arguments. Keep the server's OTP contract: expose the existing `sendEmailCode` method and a labelled code field in registration mode, pass the code as the fourth argument, and typecheck again. The pre-change `tsc` diagnostic is the red evidence. Do not loosen the shared API signature or bypass OTP.

- [x] Add Node smoke assertions for active/stale/empty selection and the session DTO backend test.
- [x] Ran smoke and backend tests red before implementation.
- [x] Add `listApplications`, require `sendMessage.application_id`, expose labelled application `<select>`, reset session/stream on scope change and filter sessions by backend `application_id`.
- [x] Update translations for label, no-active-application state, and loading/error feedback.
- [x] Re-run smoke, TypeScript typecheck and client build; update both READMEs. Browser send test remains open.

### Task 4: Render durable delegation state without false completion

**Files:** Test `thor/webfront/scripts/chat-contract-smoke.mjs`; modify `thor/webfront/packages/shared/src/types.ts`, `thor/webfront/apps/client/src/chat/useRunStream.ts`, `thor/webfront/apps/client/src/i18n/en.ts`, `thor/webfront/apps/client/src/i18n/zh-CN.ts`, `README.md`.

- [x] Add failing reducer/status assertions for durable delegation, `waiting_children`, and duplicate SSE replay.
- [x] Ran smoke red for the reducer and again for the missing EventSource listener catalog.
- [x] Extend event/status types, subscription list and stream reducer; use child/wait identity plus SSE sequence to deduplicate without claiming parent completion.
- [ ] Re-run backend delegation/SSE replay tests and browser event delivery; smoke, typecheck and README are already updated.

### Task 5: Build to Thor-owned static paths

**Files:** Test `thor/webfront/scripts/chat-contract-smoke.mjs`; modify `thor/webfront/apps/client/vite.config.ts`, `thor/webfront/apps/console/vite.config.ts`, `thor/webfront/README.md`, `README.md`.

- [x] Add failing configuration assertions that neither Vite output resolves under `backend/` and both match the static directory served by `thor/platform/main.py`.
- [x] Ran the smoke test to confirm the old path failed.
- [x] Point client/admin outputs at `thor/platform/static/desktop` and `thor/platform/static/admin`; fix Thor-only static fingerprint script.
- [x] Built both frontends, inspected output paths and served entry tests, ran `git diff --check`, and updated both READMEs.

### Task 6: Integrated evidence and review

**Files:** Update `thor/docs/app-separation/progress.md`, `thor/docs/app-separation/task_plan.md`, `README.md` as warranted.

- [ ] Run the full focused backend suite with Python 3.12, all three Thor frontend typechecks/builds, Node chat smoke, static fingerprint check, and `git diff --check`; record exact counts and warnings.
- [ ] If PostgreSQL/Redis and a registered application are available, run browser send→SSE→child delegation/cancel; otherwise record this gate as not run, not passing.
- [ ] Review the staged diff against the design and request code review before merging/claiming completion. Never call this subproject the full Thor/Commerce split.
