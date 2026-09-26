# Commerce-Owned ERP SPA Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Serve the existing desktop ERP SPA and its assets from the Commerce ERP service and package them in its own image, without yet switching the public gateway.

**Architecture:** Add a bounded `/erp` GET/HEAD file router to `MAPstore.services.shop_erp.main` using `MAPstore/static/erp` as the only static root. Existing assets return their bytes; extensionless browser deep links return `index.html`; missing assets and attempted traversal return 404. The `shop_erp` Docker stage explicitly copies the existing build output. Thor's current public route remains until the Commerce gateway is ready, so this slice is an additional owned serving path, not a false cutover claim.

**Tech Stack:** FastAPI/Starlette, pytest + HTTPX ASGI transport, Dockerfile static ownership checks.

---

### Task 1: Lock down ERP static-route behavior

**Files:** Create `MAPstore/tests/test_erp_static_entry.py`; modify `MAPstore/services/shop_erp/main.py`, root `README.md`.

- [x] Write an async HTTPX ASGI test against the actual ERP app: `/erp` redirects to `/erp/`; `/erp/` and `/erp/orders` return the same HTML containing `id="root"`; a JS path parsed from `index.html` returns JavaScript bytes; HEAD on the deep link returns 200 without a body; an unknown `.js` asset and path traversal do not return the SPA HTML.
- [x] Run `.venv/bin/python -m pytest -q -o asyncio_mode=auto MAPstore/tests/test_erp_static_entry.py` and confirm an expected route-missing failure (GET `/erp` was 404).
- [x] Implement GET/HEAD handlers with an absolute module-relative root, `Path.resolve()` + `is_relative_to()` boundary check, extensionless fallback only, and 404 for missing assets/traversal. No phone-specific ERP UI added.
- [x] Re-run the focused test and existing `backend/tests/test_shop_erp_standalone_boundary.py`; 6 passed before image test, root `README.md` updated.

### Task 2: Package ERP assets in the Commerce ERP image

**Files:** Modify `MAPstore/tests/test_erp_static_entry.py`, `MAPstore/services/Dockerfile.microservice`, root `README.md`.

- [x] Add a Dockerfile contract assertion requiring `COPY MAPstore/static/erp /srv/backend/MAPstore/static/erp` in the final `shop_erp` stage. Test failed red against the prior image definition.
- [x] Add only that COPY in the `shop_erp` stage, after the filtered source copy; no Thor static assets copied.
- [x] Add a build-time nonempty `index.html` assertion after a failing Dockerfile contract test, so an empty ERP bundle cannot silently produce an image.
- [x] Re-run focused plus standalone tests: 7 passed. `docker info` failed because the daemon socket is absent; image build is **not verified**. Root `README.md` updated.

### Task 3: Record integration boundary

**Files:** Modify `thor/docs/app-separation/progress.md` and `thor/docs/app-separation/task_plan.md`.

- [x] Confirm direct ERP service `/erp/` is tested and built `index.html`/referenced JS are present under `MAPstore/static/erp`.
- [x] Re-run the read-only artifact gate: 82 violations; `--strict` exits 1. Full split remains unfinished while Shop Compose/K8s point identity/gateway at Thor and the image copies Thor runtime source.
- [x] Final `git diff --check` exited 0; progress log records 7 passed, Docker daemon unavailable, 82 strict artifact violations, and unverified public/browser cutover. Commerce route smoke remains failed on empty `/` `apiMethods`.
