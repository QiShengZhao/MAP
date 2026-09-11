# Repository working rules

## Shop product direction (2026-09-07)

- Shop targets a general cross-border retail marketplace with multiple merchants. Prior category-themed boutique branding and associated visual concepts are retired and must not guide future work.
- Prioritize product search, category navigation, comparable offers, destination-aware availability, merchant identity, and order/fulfillment clarity. AI assistance is an optional shopping aid.
- The current reconstruction proposal is `docs/shop-marketplace-reconstruction.md`; its target capabilities are proposals, not claims of implemented or deployed behavior. This direction supersedes conflicting older branding plans.

## ERP product boundary (2026-09-10, mandatory)

- ERP is a web-only product for desktop browsers. Do not add a separate mobile ERP product, phone-specific navigation, or mobile ERP acceptance requirements unless the user explicitly changes this scope.
- Preserve existing desktop ERP business functionality when correcting out-of-scope mobile changes. Do not roll back entire files or unrelated work.
- Buyer-facing Shopfront still supports mobile browsers. The ERP storefront editor's mobile preview represents the buyer storefront and must remain available.
- Development plans, delegated prompts, and acceptance reports must distinguish desktop ERP from desktop/mobile Shopfront. Historical mobile ERP checks do not establish a supported product capability.

## README synchronization (mandatory)

- Every change to code, tests, migrations, configuration, build files, deployment files, or infrastructure must update `README.md` in the same change.
- Update the affected README status, capability matrix, API, architecture, project structure, deployment, or verification description so it matches the code truthfully.
- A code change without a corresponding `README.md` update is incomplete and must not be committed or pushed.
- Before committing, verify that any staged code change is accompanied by a staged `README.md` change.

## Production delivery standard (mandatory)

- When the user asks to launch, go live, deploy to production, or validate against launch standards, treat the request as an end-to-end production delivery. A minimal patch, prototype, local-only fix, partial audit, or list of follow-up work is not completion.
- Complete every engineering-fixable P0 and P1 item within the requested scope. Do not defer large, difficult, cross-service, migration, test, deployment, observability, security, performance, or integration work to the user merely because a smaller patch is available.
- Delivery includes, as applicable: code and configuration, schema/data migrations, dependency and image builds, secret wiring without disclosure, deployment manifests, rollout, health/readiness probes, cross-service integration, production-like end-to-end tests, security and money-safety checks, observability, backup/rollback preparation, and truthful documentation.
- Do not declare a production task complete until the requested production environment is deployed and verified on its real entry points. Local tests and sandbox tests are necessary evidence, but they do not substitute for production rollout and post-deploy smoke checks.
- Use explicit release gates with fail-closed behavior. Record the exact commands/checks and distinguish verified facts from assumptions. Never weaken a gate, fabricate business data, or silently fall back to fake services to obtain a passing result.
- Inputs that only the user or business owner can decide—such as countries served, prices, shipping fees, delivery SLAs, legal text, live-account approval, or credentials not already authorized—must normally be requested as concrete blockers. If the user authorizes using industry/platform standards, research current authoritative benchmarks and choose conservative, reversible launch defaults; document the benchmark, assumptions, and rollback/edit path instead of returning the decision to the user. Continue all independent engineering work while waiting, and never present those business decisions as engineering work left for the user to finish.
- Preserve the requested product boundary. If the user excludes a subsystem (for example Agent), do not change, deploy, or broaden into that subsystem while completing the rest of the production delivery.
