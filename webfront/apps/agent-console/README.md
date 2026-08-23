# Agent Console

This app is a thin, API-only view of the Agent Control Plane. It owns no
backend models, database connections, connector transport, or local fallback
data. Every request carries an explicit `tenant_id` and `env` context.

The current Agent API intentionally has no list operation for Applications or
Policies. Those pages therefore show an explicit unavailable state until the
corresponding API contract is implemented; they do not infer records from
other endpoints. Several other control-plane endpoints currently return 501
until their service provider is configured, which is also rendered as
unavailable.

Secret material is never accepted or displayed. Connector forms accept only a
`secret_ref`; record and error rendering recursively redacts sensitive fields,
nested values, and URL userinfo. Mutations include an idempotency key, and
binding mutations expose an approval reference field.
