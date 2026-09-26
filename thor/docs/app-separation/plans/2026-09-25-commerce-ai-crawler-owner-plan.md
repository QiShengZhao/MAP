# Commerce AI Crawler Boundary Plan

**Goal:** Catalog SEO and crawler middleware must not import or ship Thor's `ai_crawler.py` implementation. Thor keeps its own middleware; Commerce owns its own copy of the behavior, with Commerce environment configuration.

**Scope:** `MAPstore/services/shop_catalog/ai_crawler.py`, Catalog main/SEO imports, Catalog Dockerfile allow-list, focused tests, root/Commerce READMEs and app-separation progress. No service routing, identity or analytics-schema changes.

1. [x] Add failing Commerce ownership/behavior tests: Catalog imports Commerce module, Dockerfile does not COPY Thor crawler, crawler recognition/middleware keep existing observable behavior, and absent GA credentials cause no outbound event. Initial run: 3 failed (new module absent).
2. [x] Implement Commerce-owned module with crawler UA identification, request marking, response header/logging, optional GA4 MP call using Commerce-owned environment variables; change Catalog imports and Dockerfile.
3. [x] Run focused crawler, SEO and Catalog entry tests with correct async pytest mode, strict boundary scans, `git diff --check`; update READMEs and progress with remaining failures. A GA failure-log secret test was added red/green; final combined suite 62 passed; import/artifact violations remain 778/76. No Docker/production claim without image build.
