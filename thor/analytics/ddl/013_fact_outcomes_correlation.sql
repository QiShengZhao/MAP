-- 4F outcome correlation fields for already-created Doris fact tables.
-- 002_fact_tables.sql contains these columns for new installs; this is the
-- idempotent upgrade path before the PG sync job starts selecting them.
USE thor_analytics;

ALTER TABLE fact_outcomes ADD COLUMN IF NOT EXISTS correlation_version INT;
ALTER TABLE fact_outcomes ADD COLUMN IF NOT EXISTS metric_name VARCHAR(64);
ALTER TABLE fact_outcomes ADD COLUMN IF NOT EXISTS metric_version INT;
ALTER TABLE fact_outcomes ADD COLUMN IF NOT EXISTS source_signal_id VARCHAR(36);
