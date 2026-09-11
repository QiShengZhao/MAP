-- 4F rollout for already-created Doris ODS tables.
-- 008_ods_analytics_events.sql contains these columns for new installs; this
-- idempotent ALTER is the upgrade path before pg_sync starts selecting them.
USE thor_analytics;

ALTER TABLE ods_analytics_events ADD COLUMN IF NOT EXISTS actor_scope VARCHAR(24);
ALTER TABLE ods_analytics_events ADD COLUMN IF NOT EXISTS locale VARCHAR(16);
ALTER TABLE ods_analytics_events ADD COLUMN IF NOT EXISTS context STRING;
ALTER TABLE ods_analytics_events ADD COLUMN IF NOT EXISTS occurred_at DATETIME;
ALTER TABLE ods_analytics_events ADD COLUMN IF NOT EXISTS consent VARCHAR(24);
ALTER TABLE ods_analytics_events ADD COLUMN IF NOT EXISTS source_version VARCHAR(32);
ALTER TABLE ods_analytics_events ADD COLUMN IF NOT EXISTS schema_version INT;
ALTER TABLE ods_analytics_events ADD COLUMN IF NOT EXISTS event_version INT;
ALTER TABLE ods_analytics_events ADD COLUMN IF NOT EXISTS idempotency_key VARCHAR(128);
