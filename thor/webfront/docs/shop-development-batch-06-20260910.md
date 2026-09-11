# Shop development batch 06 / 2026-09-10

## T15 telemetry data minimization

Existing Order-service ingestion already owns event versions, keyed deduplication
and server receipt times. The Shopfront v1 adapter currently has no consent
authority and intentionally does not send optional analytics; this batch does
not grant consent or activate that adapter.

The existing legacy sender now strips URL queries/fragments from paths and
referrers, removes referrer credentials, and applies the existing metadata
allowlist with free-text collection disabled. Reserved event/session/path/meta
fields cannot be overwritten by extra attribution values. Established event
names and server authority are preserved; no browser event becomes payment proof.

Changed: `Shopfront/src/lib/analytics.ts`; added
`Shopfront/src/lib/analytics-minimization.test.mjs` (paths relative to
`MAPstore/webfront/apps/shopfront`). Tests inspect actual serialized outbound
payload with a captured transport, not a real analytics service call.
Full T15 funnel dashboards, campaigns and operational alerts are not declared
complete by this narrowly scoped privacy improvement. No legal compliance
certification, production deployment, commit or push is claimed.

Four actual outbound-payload/helper tests and Shopfront typecheck passed. The
unit transport captures serialized requests; it does not pretend to be real
backend ingestion or a payment source. No consent defaults were changed.
