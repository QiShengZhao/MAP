> **Scope correction / 2026-09-10:** ERP is desktop-browser web only. The phone-specific ERP layout work recorded below was outside the user-approved scope and is withdrawn from delivery claims. Historical 390px ERP screenshots and mobile checks are not acceptance criteria or evidence of a supported ERP mobile product. Preserve desktop business functionality and the editor mobile preview of buyer-facing Shopfront. Desktop rollback results are recorded separately; no production deployment is claimed.

# Shop development batch 02 / 2026-09-10

## Scope

This batch continues the development plan after commit `7d346b8`. It does not
claim completion of all T00-T17 tasks, production deployment, or production
payment/refund verification. Browser acceptance uses Playwright, not desktop
computer control. Tests may use isolated data; application responses must not
silently substitute mock business data.

| Work item | Owner | Required outcome |
| --- | --- | --- |
| T08 editor history | Galileo / Terra | Undo and redo content edits without rolling back server revisions or losing edits during an in-flight save |
| T10 schedule operations | Curie / Terra | Tenant-scoped paginated schedule history, explicit parent/restore association, safe cancellation and cancellation audit |
| T14 merchant preparation | Erdos / Terra | A read-only checklist derived from real service-owned facts, with actionable existing routes and explicit unknown/error states |
| T17 discovery release contract | Main agent | A mandatory read-only check of theme, marketplace identity/pricing, and invalid-preview rejection |

## Write ownership

- Galileo owns the editor component, history state and history acceptance tests.
- Curie owns publishing APIs, the schedule panel, schedule API adapter and migration `0196` following `0195`.
- Erdos owns the new preparation API/component and its ShopProfile integration.
- The main agent owns shared service router integration, release-gate scripts and README synchronization.
- No automatic commit, push or production deployment is included in this batch.

## T17 implemented contract

`backend/scripts/verify_shop_discovery_contract.py` is invoked by the existing
`backend/scripts/shop_release_gate.sh`; it does not replace the gate's payment,
carrier, SMTP, evidence, build or transaction prerequisites.

The standalone command requires an explicit HTTP(S) origin without credentials,
query parameters or an application subpath. It makes only anonymous GET requests,
does not follow redirects, caps each response at 2 MiB and bounds request timeouts.
Loopback connections bypass ambient proxies; remote targets retain the configured
proxy behavior.

| Check | Pass condition |
| --- | --- |
| `/v1/shop/storefront/theme` | HTTP 200 with a legitimate theme object or explicit null; no explicit mock/fallback response |
| `/v1/shop/marketplace/products?page=1&page_size=12` | HTTP 200, non-empty products, seller tenant and store slug, product identity, integer nonnegative minor-unit price and uppercase three-letter currency |
| Invalid preview token frame | An explicit 401/403/404/410 denial, not an HTML success, redirect or server error |

Empty catalogs remain a genuine state in the product UI, but do not pass this
release gate. A legitimate default theme passing its contract does not prove that
a merchant has published a page. Evidence contains status codes, counts and
response hashes, not response bodies or credentials. Passing this checker is not
a claim of real inventory, provider delivery, complete checkout or production
certification.

### Completed local verification

```sh
PYTHONPATH=backend:. /tmp/map-shop-delivery-20260910-venv/bin/python -m pytest \
  -q --no-cov backend/tests/test_shop_discovery_contract.py
```

Result: 22 passing tests. The isolated HTTP fixture verifies read-only transport,
redirect refusal, failure exit codes, evidence redaction, malformed business
contracts and fail-closed behavior. Initial localhost requests were intercepted
by the environment proxy; loopback bypass was added and the suite then passed.
This HTTP fixture is test infrastructure, not a replacement application API.

The complete existing release-gate test file also passed, not only its source-contract case:

```sh
PYTHONPATH=backend:. /tmp/map-shop-delivery-20260910-venv/bin/python -m pytest \
  -q --no-cov backend/tests/test_shop_release_gate.py
```

Result: 15 passing tests, reported by the main agent. These results verify the
read-only discovery checker and its integration into the existing release gate;
they do not record a production gate execution or a production deployment.

## T08 local acceptance

Galileo reports 6/6 history unit tests passing. Real Playwright acceptance covers
add/remove/copy, property edits, visibility, order and template undo/redo;
undo followed by new input while a save is in flight; and resetting history after
loading the server version following a real 409. Server revision counters are
not rolled back by content history operations.

- Screenshot: `/tmp/map-editor-history.png`.
- Browser evidence: `/tmp/map-editor-history-evidence.json`.
- ERP `npm run typecheck && npm run build`: exit 0, including the T10 panel.

## T10 schedule management and evidence

The existing publishing pipeline is retained. Both authorized storefront prefixes
(`/v1/erp/storefront` and `/v1/platform/storefront`) expose:

| Endpoint | Contract |
| --- | --- |
| `GET /pages/{pageId}/schedules` | Tenant/page-scoped list; optional `status`; `offset=0`, `limit=50`, maximum 100; returns `schedules`, `total`, `offset`, `limit` |
| `POST /pages/{pageId}/schedules/{scheduleId}/cancel` | No body; cancels only `scheduled` tasks; terminal task returns 409; returns cancelled IDs, actor/time and `published_unchanged=true` |

Queued tasks retain the existing status name `scheduled`; other states are
`executed`, `conflict`, and `cancelled`. Responses include expected published
revision, timestamps, creator, cancellation audit, conflict explanation,
`can_cancel`, parent/restore IDs, and relationship information. Old standalone
or unlinked tasks display `unlinked` with an explanation; links are never guessed
from matching revisions.

Cancelling a parent and its explicitly linked queued restoration tasks is one
transaction. A parent that already executed cannot be cancelled, but its pending
restoration can be cancelled individually. Neither operation rolls back the
current published pointer. Worker and cancellation use page-before-schedule
locking and conditional status writes. The worker rejects a restoration whose
same-tenant, same-page parent did not execute, and rejects publication revision
conflicts after a later manual publication.

### Migration and owner schema

`backend/alembic/versions/20260910_0196_storefront_schedule_cancellation.py` has
`revision='0196'`, `down_revision='0195'`. It adds nullable `parent_schedule_id`,
`cancelled_by`, `cancelled_at` and a parent index to the existing ERP-owned
`erp_storefront_publication_schedules` table. Table ownership, RLS and runtime
grant registration remain with that existing table. No old association is
inferred or backfilled.

Upgrade is idempotent and preserves legacy rows. Downgrade deliberately raises
instead of deleting associations or cancellation audit; application rollback
must retain these additive columns and history. The migration was also applied
to the existing isolated ERP browser-harness database without reseeding.

The owner schema runner's missing-column DDL uses `ADD COLUMN` for SQLite and
retains `ADD COLUMN IF NOT EXISTS` for PostgreSQL, after the existing missing-column
inspection. A real legacy 0193 table was upgraded through owner bootstrap and
passed the schema contract, retaining its original row with null new fields.

### Backend and browser verification

```sh
/tmp/map-shop-delivery-20260910-venv/bin/python -m pytest \
  backend/tests/test_storefront_schedules.py \
  backend/tests/test_storefront_publishing.py \
  backend/tests/test_commerce_schema_release.py -q --no-cov --tb=short
```

Tests were run in stages as cases were added: 26 passed in the initial combined
run; the expanded schedule file then had 10 passing cases and one SQLite DDL
failure. After fixing that compatibility issue, the failed upgrade case and the
complete schema release suite passed together (14 tests):

```sh
/tmp/map-shop-delivery-20260910-venv/bin/python -m pytest \
  backend/tests/test_storefront_schedules.py::test_owner_release_upgrades_legacy_schedule_columns \
  backend/tests/test_commerce_schema_release.py -q --no-cov --tb=short
```

All 11 schedule cases, 5 existing publishing cases and 13 schema cases therefore
have passing evidence across these runs. Coverage includes real SQLite and ASGI
registration/login, tenant authorization, pagination, persisted cancellation
actor, parent/child transaction rollback, independent-session cancellation/worker
competition, legacy unlinked handling, migration upgrade/rollback policy, and
actual wall-clock ticks without overriding the worker clock. The wall-clock
cases verify due publication and restoration, plus a later manual publication
remaining current when the restore conflicts. These are local SQLite results;
this batch provides no new PostgreSQL concurrency or RLS proof.

`MAPstore/webfront/apps/erp/src/storefront/StorefrontSchedulesPanel.tsx` provides
refresh, status filtering, pagination, cancellation and audit display. Galileo
integrated it in the editor and reported ERP typecheck/build exit 0. Playwright
observed GET schedules 200 with total 10, then a real cancellation of a legacy
single restoration task returning 200, `status=cancelled`, persisted
`cancelled_by/cancelled_at`, and `published_unchanged=true`.
Screenshot: `/private/tmp/map-history-schedules-panel.png`.
New parent/child cascade cancellation and executed-task 409 were verified by
backend behavior tests, not by this browser run. The local HTTP/dev processes
were stopped after acceptance; the original isolated SQLite data was retained.

## T14 merchant preparation: verified local scope

The main agent formally mounted
`MAPstore.services.shop_erp.opening_readiness_api.router` in ERP main, after
`storefront_internal_api.router`. `GET /v1/erp/opening-readiness` is reached through
the existing platform gateway. Final API and browser acceptance use that gateway
and the actual service mount, without temporary router registration or mirrored
cross-owner data. Earlier temporary-mount results are superseded by these runs.

### Files and real configuration entry

- `MAPstore/services/shop_erp/opening_readiness_api.py`: read-only fact aggregation.
- `MAPstore/webfront/apps/erp/src/components/OpeningReadinessChecklist.tsx`: tenant-keyed checklist, explicit input scope, retry and error display.
- `MAPstore/webfront/apps/erp/src/components/OpeningPolicySetup.tsx`: explicit user-driven creation of an empty policy CMS draft, using existing authorized APIs.
- `MAPstore/webfront/apps/erp/src/pages/ShopProfilePage.tsx`: checklist/policy integration and merchant/self-operated entry guard.
- `backend/tests/test_opening_readiness.py`: owner-separated database and gateway/API regression tests.
- `backend/tests/opening_readiness_playwright.cjs`: real local browser acceptance script.
- `README.md`: this batch's facts and environment limits only; no historical release claims were rewritten.

The policy entry is `/store?tab=profile#return-policy-config`. It reads the current
site and pages through `/v1/erp/storefront/pages`, and explicitly creates an empty
`returns` page through the existing site/page creation APIs when requested by an
owner/admin. No merchant policy wording is generated. The existing `/store/design`
editor lets the user select that page, enter a rich-text policy, save and publish.
Configuration writes remain separate from the read-only checklist and retain the
existing owner/admin gate. Catalog routes and RPCs forward these existing CMS
operations to ERP, the storage owner; no new RPC or migration was required.

### Fact interpretation

| Item | Authoritative source and boundary |
| --- | --- |
| Shop identity | Platform `seller_shop_by_tenant` RPC. `exists:false` without tenant_id is valid pending; an existing shop must match the current tenant. Active status and a slug are facts, not checkout certification. |
| Products | Catalog product statistics RPC with strict count validation. Missing Catalog configuration or invalid counts are error, not a local fallback or fabricated zero. Active products do not imply SKU stock. |
| Shipping | ERP carrier configuration and existing destination-readiness checks. No carriers is pending; configured carriers without destination input are unknown. Manual fulfillment eligibility is not a live provider booking. |
| Publication | ERP current publication pointer joined to its immutable release. Drafts, schedules and historical releases alone do not count. |
| Selected product sale rules | Existing sale-readiness plus tenant-owned Catalog product/SKU checks. Missing destination or required SKU is unknown. This checks policy/window/batch/special-goods constraints, not generic stock, payment, freight quotes or complete checkout. |
| Published after-sales policy | ERP `erp_website_sites`, `erp_website_pages`, `erp_storefront_page_releases`; current published default site, `returns` page, valid release pointer and visible nonempty rich-text body. No policy, draft-only or no visible body is pending; country-limited text without destination input is unknown; read failure is error. |

The checklist has no completion percentage. Failed refresh hides stale facts.
Platform managers and ordinary members are rejected; merchant and self-operated
sessions are restricted to their current authorized tenant.

The Shop `/policy/returns` page remains frontend i18n static wording, not a
tenant-owned policy configuration store. Order's `return_requests.return_address`
is a per-RMA address, not a merchant default address. A verified CMS policy does
not assert static-policy synchronization, default return address, SLA, legal
approval, buyer checkout success or full T14 completion.

### Final commands and evidence

```sh
PYTHONPATH=backend:. /tmp/map-shop-delivery-20260910-venv/bin/python -m pytest \
  backend/tests/test_opening_readiness.py -q --no-cov -o addopts=''
cd MAPstore/webfront
npm run typecheck --workspace=@map/erp
npm run build --workspace=@map/erp
```

Results: **6 passed** for the gateway/API suite; final ERP typecheck and build
both **exit 0**, run after the final policy changes. Vite reports a non-failing
future native config-loader warning concerning `__dirname`. Generated output is
under `MAPstore/static/erp/`; no production upload or deployment was performed.

With the existing isolated `backend/tests/storefront_local_acceptance_harness.py`
serving the platform app at loopback port 8194 and ERP Vite at 5194, the final
browser command was:

```sh
MAP_PLAYWRIGHT_MODULE=/Users/feifei/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright \
  node backend/tests/opening_readiness_playwright.cjs
```

Playwright passed real login, gateway checklist requests, selected product checks,
failed-refresh handling, configuration links and mobile overflow checks. It also
created a policy draft, entered real test text through the editor, saved,
published with HTTP 200 and read back policy status `ready` through the checklist.
No response payload was fabricated; only the explicit network-error case aborts
the browser request.

- Superseded screenshots: `/tmp/map-opening-readiness-mobile.png` and `/tmp/map-opening-policy-published.png`. Their original mobile-fit claim was a false positive: only checklist-local width was asserted while the ERP shell retained a 1024px minimum width. They are not evidence of 390px adaptation.
- Corrected mobile screenshots: `/tmp/map-opening-readiness-mobile-390.png` and `/tmp/map-opening-policy-mobile-390.png` (390 x 844).
- Corrected desktop screenshots: `/tmp/map-opening-readiness-desktop-1440.png` and `/tmp/map-opening-policy-desktop-1440.png` (1440 x 1100).
- API tests also cover empty shop DTOs, absent upstream configuration, tenant mismatch, role rejection, country-limited policies and injected ERP read failures.
- Environment limit: the isolated login dashboard emitted analytics SQLite `metric_specs` missing-table errors. These are outside the asserted readiness/CMS routes; no whole-site error-free claim is made.
- T14 added no table, model or migration. This batch's schema addition remains Curie's `0196`, following `0195`.
- T14's temporary harness/dev processes were stopped and its temporary SQLite directories removed. The final build started no persistent service. No production writes or Git operations were performed.

## Final batch regression reports

### T14 responsive acceptance correction

The main agent identified the original mobile false positive. The narrow fix
updates `MAPstore/webfront/apps/erp/src/components/Layout.tsx`,
`MAPstore/webfront/apps/erp/src/index.css`, the ShopProfile wrapper and the existing
T14 Playwright script. The shell no longer imposes 1024px minimum width; mobile
navigation starts closed and can be opened/closed, the header compacts, workspace
tabs wrap and T14 policy fields stack. The desktop sidebar and two-column content
remain. No blanket `overflow-x:hidden` workaround was added; the previous mobile
body overflow suppression was removed.

The corrected Playwright run passed at actual 390px and 1440px viewports, asserting
`document.documentElement.scrollWidth <= window.innerWidth + 1` and independently
checking the main scroll container's content width. It checks closed mobile
navigation, opens/closes it, fills and submits the policy form at 390px, follows
its editor link, then performs the existing editor save/publish at desktop width
and confirms the policy readback. It does not claim mobile editor acceptance.
Both mobile policy-operation and desktop checklist screenshots were visually
inspected after capture. Final ERP typecheck plus build were rerun after these
layout changes and both exited 0. The isolated harness/dev processes were stopped
and this correction's temporary database directory was removed. No API/business
feature, migration or production change was added by the layout correction.

The main agent additionally reports:

- T17 discovery contract: **22 passed**; existing release-gate suite: **15 passed**, as recorded above.
- `node --test editor-history.test.cjs`: **6 passed**.
- `PYTHONPATH=backend:. envpython -m pytest -q --no-cov backend/tests/test_storefront_schedules.py backend/tests/test_commerce_schema_release.py backend/tests/test_storefront_publishing.py`: **29 passed, exit 0** in one merged run. `envpython` denotes the main agent's configured environment interpreter. This supersedes the staged aggregate description for those three files, not their detailed coverage boundaries.

These are scoped local test results, not a whole-repository test pass. This batch
provides no new PostgreSQL concurrency/RLS proof and does not negate earlier
batches' local PostgreSQL evidence.

## Remaining batch boundary

T08, T10, T14's described checklist/policy scope and T17 have the local evidence
above. Formal T14 gateway integration is no longer pending. Default merchant
return-address/SLA configuration and static policy synchronization are not
claimed by the published-policy fact. No production deployment, production
transaction validation or completion of the entire T00–T17 plan is claimed.

## Acceptance requirements for parallel work

- Undo/redo must cover add, remove, copy, visibility, sorting, properties and template changes; typing into form fields retains native undo behavior.
- History is reset across page changes and explicit loading of a conflicting server version; server revision counters are never rewound.
- Schedule cancellation and worker claims must be coordinated transactionally; cancellation must not undo an already published version.
- Restore tasks must be explicitly associated with their parent schedule. Unlinked legacy records are not matched heuristically.
- Preparation facts must be read from their owning services and must not be mirrored into another database merely to satisfy a test.
- Missing information and failed upstream calls must not turn into fabricated completion percentages.
- Final implementation paths, commands, screenshots and unverified environment boundaries are recorded when each work item returns evidence.

## ERP desktop-only scope correction completed

The out-of-scope phone layout was surgically removed from
`MAPstore/webfront/apps/erp/src/components/Layout.tsx`,
`MAPstore/webfront/apps/erp/src/index.css`, and
`MAPstore/webfront/apps/erp/src/pages/ShopProfilePage.tsx`.
The ERP shell again uses its 1024px desktop minimum width. Existing business
features and the editor's buyer-storefront mobile preview are retained.
`backend/tests/opening_readiness_playwright.cjs` now accepts desktop ERP only.

Terra reported ERP typecheck and build exit 0, and the 1440px desktop Playwright
run exit 0, covering readiness and policy creation, save, publication and readback.
Temporary services were stopped and the temporary database cleaned. These are
local checks, not a production deployment. The earlier mobile-layout section
is historical, withdrawn work and must not be counted as delivered capability.
