# Commerce JWT Authority Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use test-driven-development and execute each checked step in order. The user explicitly chose the current `main` checkout; do not create a worktree or commit this incomplete split.

**Goal:** Give Commerce an independent, fail-closed access-token signing/verifying primitive that neither imports Thor nor accepts Thor tokens.

**Architecture:** `MAPstore/identity/tokens.py` owns a fixed Commerce issuer/audience, explicit `kid` keyring and 15-minute access tokens. Keys come only from `COMMERCE_JWT_KEYS` and `COMMERCE_JWT_ACTIVE_KID`; absent, short, malformed or Thor-equal keys fail before issue/verify. The module does not query identity data or authorize a human: the future Commerce identity service must resolve current membership before issuing and Commerce services must enforce revocation separately. No legacy token fallback is added.

**Tech Stack:** Python 3.12, PyJWT (installed project dependency), pytest.

---

### Task 1: Isolated key authority and token contract

**Files:** Create `MAPstore/identity/__init__.py`, `MAPstore/identity/tokens.py`, `MAPstore/tests/test_identity_tokens.py`; modify `README.md` and `MAPstore/README.md`.

- [x] Write tests first. Import `MAPstore.identity.tokens` dynamically; assert its AST has no `thor`/`thor_platform` import. With `COMMERCE_JWT_KEYS={"commerce-v1":"commerce-test-key-at-least-32-bytes"}` and `COMMERCE_JWT_ACTIVE_KID=commerce-v1`, `issue_access("u1", "t1", "owner")` then `verify_access(token)` returns `sub/tid/role/typ` and header `kid=commerce-v1`. Without the Commerce keyring, with a short key, or with a key matching `JWT_SECRET`, issue and verify raise `CommerceTokenConfigError` without printing secrets. A Thor-style `jwt.encode` token with only `sub/tid/role/typ/iat/exp/jti` must raise `jwt.InvalidTokenError`; missing kid, wrong issuer/audience/type and expired token also fail. Added multi-audience rejection after first green run.
- [x] Ran `.venv/bin/python -m pytest -q MAPstore/tests/test_identity_tokens.py --disable-warnings`; 15 tests failed due module missing (red).
- [x] Implemented `CommerceTokenConfigError`; `_keyring()` parses JSON mapping, validates nonblank active kid and each key length >=32 UTF-8 bytes, rejects equality with configured Thor key material, and never echoes source values. `issue_access()` signs HS256 with explicit `kid`, `iss="commerce"`, `aud="commerce-api"`, `typ="access"`, `iat`, `nbf`, `exp=iat+900`, `jti`; `verify_access()` requires all fields, exact issuer/audience/type/role/subject/tenant, rejects unknown/missing kid and wrong algorithm. No Thor package import or `JWT_SECRET` fallback.
- [x] Re-ran focused tests: 16 passed after the exact-audience test failed first and the verifier was tightened. Updated both READMEs truthfully: this is only a token primitive, not an identity server, migrated users, revocation integration or deployable Commerce login.

### Task 2: Verification and follow-on gate

**Files:** Modify `thor/docs/app-separation/{task_plan,findings,progress}.md`.

- [x] Re-ran token tests and existing gateway tests: 22 passed, 1 warning. Strict AST/artifact scans still fail at 721/76 after the adjacent DB-domain-name slice; `git diff --check` exited 0. Identity DB, current-membership and revocation authorities are absent, so `MAPstore/runtime/auth.py` was not switched to the new token primitive.
