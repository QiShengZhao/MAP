# Thor / Commerce six-block completion plan

> Execute the approved hard-split design on the user's current main checkout. Preserve all existing changes. Git commit/push require user authorization and verified code gates; the user has now authorized pushing main. Live-data deletion or production cutover additionally require a resolved target, explicit authority and verified rollout gates.

**Goal:** Finish independent identity, Commerce shop ownership and management audit, application-scoped service authentication, registered signal/outcome connectivity, legacy database adoption tooling, and real build/integration evidence.

**Architecture:** Identity facts belong to Commerce identity; seller shops belong to Commerce Catalog. Thor retains only Thor facts and explicitly registered application connectors. Cross-application secrets are distinct from either application's internal service secret. Legacy adoption requires exact schema/data reconciliation and explicit backup/freeze evidence; never silently stamp. Release gates distinguish local fixtures from restored historical/live data.

**Tech stack:** FastAPI, SQLAlchemy/Alembic, HTTPX, Redis, native PostgreSQL 15 / explicit isolated Docker PostgreSQL 16, pytest, Chrome/Playwright and existing npm workspaces.

**Status (2026-09-28):** Blocks 1–5 are implemented and have owner/isolated real database regression evidence. Fresh complete Thor regression is 1786 passed / source coverage 57.24%, and Commerce is 1170 passed / source coverage 40.52%; both retain the 40% gate and exit 0. The retained SQLite lock skip has a default-executing real PG16 counterpart. Block 6 has locked frontend installs/builds, exact service wiring, 86 artifact/release checks, 4/20 frontend boundary checks and seven real HTTP/browser checks, but application images are blocked by Docker Hub token EOF and real historical migration/production cutover require an explicitly supplied environment. Checked items below are engineering/fixture completion, not proof of production rollout.

## 1. Identity data and owner APIs

- [x] Test migration with preserved IDs, verified password hashes, explicit Commerce admin allowlist, conflicts and orphan references; assert sessions/tokens are never copied.
- [x] Implement `MAPstore/identity/migrate.py` inspect/copy/verify and copy receipts using source reflection rather than Thor ORM imports. Source remains read-only, target conflicts fail closed.
- [x] Add authenticated Commerce identity owner DTOs for tenant/user/member facts. Switch human auth to Commerce only and remove legacy Thor verification from Commerce's normal runtime.
- [x] Verify separate source/target PostgreSQL fixtures, socket/TCP aliases and independent cluster identifiers.
- [ ] Apply and reconcile the selected real historical accounts using the deployment owner's configured source and administrator allowlist.

## 2. Commerce seller ownership and management/audit

- [x] Test Catalog seller lifecycle and Commerce-only tenant/user dependencies, including disabled merchant and platform-manager restrictions.
- [x] Move SellerShop authority from Thor into Commerce Catalog; add migration/copy/verify, replace runtime clients and restore exact gateway management routes.
- [x] Add durable owner-side management audit with authenticated actor context, bounded secret-free facts and business mutation in the same transaction; remove ephemeral cross-owner audit delivery from the management success path.
- [x] Assert Thor's current metadata/routes do not own SellerShop or Commerce tenant attributes.
- [ ] Apply and reconcile the real historical SellerShop manifest after Identity migration.

## 3. Service authentication and connectors

- [x] Test distinct per-app internal credentials and cross-app connector credentials; reject old shared secrets, empty tokens and caller-supplied identity overrides.
- [x] Wire Commerce owner transport/verification to Commerce-only credentials, and Thor-to-Commerce adapters to separately provisioned connector credentials. Keep comparison constant-time and fail closed.
- [x] Use registered application's tenant/environment/binding and least-privilege policy for external reads/writes, not a user's JWT or a global internal token.
- [ ] Inject and rotate target-environment credentials and approve its actual connector scopes.

## 4. Signals and outcomes

- [x] Test registered app scope, bounded observation DTOs, durable cursor/state, restart replay, idempotent delivery and unavailable owner preserving pending decisions.
- [x] Implement generic registered HTTP connector and signal/outcome lifecycle without importing integration Commerce implementations.
- [x] Connect Commerce published observation API and outcome receiver; validate tenant/env/schema and preserve source provenance. Real PostgreSQL/Redis/native HTTP round-trip passed.
- [ ] Register the actual target applications and verify their real endpoint/provenance/write policies.

## 5. Legacy adoption

- [x] Test exact known-revision/schema inventory, wrong-owner/unknown revision rejection, no side effects in dry run and stale reconciliation evidence rejection.
- [x] Implement explicit inspect/verify/adopt CLI for Thor and Commerce owners with backup/freeze receipt; refuse inferred legacy histories, data loss and unsafe implicit baseline adoption.
- [x] Rehearse empty/legacy PostgreSQL fixture schemas, backup/restore and post-adoption upgrade. Security reviews cover complete policies, trigger WHEN, column ACL, SECURITY DEFINER, enum ACL/ownership and physical database identity.
- [ ] Reconcile the actual historical databases and their real backup/restore/write-freeze evidence; fixture receipts must never substitute for this gate.

## 6. Deployment and release evidence

- [x] Wire default Commerce identity, owner credentials, all migration jobs and exact provider callback URLs into Compose/K8s/env samples; signed payout callbacks use an exact Order route without human manager authentication.
- [x] Build both frontend workspaces and inspect source/COPY boundaries; real service RPC/auth/tenant isolation and fail-closed SMTP readiness passed.
- [x] Exercise Commerce manager/merchant desktop ERP and mobile buyer browser entrypoints through actual isolated HTTP services; shop suspend/resume and persistent audit passed.
- [ ] Build all application images and run packaged entrypoints. Docker Hub base-image token EOF is an explicit blocker, not a successful image gate.
- [ ] Exercise fresh Thor chat/delegation with the target's real model/configuration and verify all requested external providers; existing unit/lifecycle evidence is not fresh production E2E.
- [x] Complete the final owner regression and source coverage, reject nonexecuting/misordered frontend CI gates, verify Thor's clean locked install/build, and publish exact evidence in root README and the existing planning log.
- [ ] Deploy to the explicitly supplied environment, verify real entrypoints and perform the authorized traffic switch/rollback rehearsal.
