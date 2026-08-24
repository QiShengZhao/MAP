# Agent Console

This app is a thin, API-only view of the Agent Control Plane. It owns no
backend models, database connections, connector transport, or local fallback
data. Every request carries an explicit `tenant_id` and `env` context.

Applications and AccessPolicies list through the Agent API. The Console's
Policies page uses `/v1/agent-control/access-policies`, matching the backend
route; it does not infer records from other endpoints or claim runtime
authorization has been wired. Several other control-plane endpoints currently
return 501 until their service provider is configured, which is rendered as
unavailable.

Secret material is never accepted or displayed. Connector forms accept only a
`secret_ref`; record and error rendering recursively redacts sensitive fields,
nested values, and URL userinfo. Mutations include an idempotency key, and
binding mutations expose an approval reference field.
