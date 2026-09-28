-- Run once as the database bootstrap owner/admin for each shop database.
-- The script is also mounted into fresh Postgres containers.  It deliberately
-- does not make *_runtime the database owner or a superuser: FORCE RLS must
-- remain effective for requests.  Migrations/bootstrap run as *_admin.
DO $$
DECLARE
  db_name text := current_database();
  runtime_name text;
BEGIN
  runtime_name := CASE db_name
    WHEN 'shop_catalog' THEN 'catalog_runtime'
    WHEN 'shop_order' THEN 'order_runtime'
    WHEN 'shop_support' THEN 'support_runtime'
    WHEN 'shop_erp' THEN 'erp_runtime'
    WHEN 'commerce_identity' THEN 'commerce_identity_runtime'
    ELSE NULL
  END;
  IF runtime_name IS NULL THEN
    RAISE EXCEPTION 'unexpected shop database: %', db_name;
  END IF;

  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = runtime_name) THEN
    EXECUTE format(
      'CREATE ROLE %I LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS',
      runtime_name, runtime_name);
  ELSE
    -- Safe to run during a controlled cutover as the admin role.  This is
    -- intentionally never executed by the application process.
    EXECUTE format(
      'ALTER ROLE %I NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS',
      runtime_name);
  END IF;

  EXECUTE format('GRANT CONNECT ON DATABASE %I TO %I', db_name, runtime_name);
  EXECUTE format('GRANT USAGE ON SCHEMA public TO %I', runtime_name);
  EXECUTE format(
    'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO %I',
    runtime_name);
  EXECUTE format(
    'GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA public TO %I',
    runtime_name);
  EXECUTE format(
    'ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO %I',
    runtime_name);
  EXECUTE format(
    'ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE, SELECT, UPDATE ON SEQUENCES TO %I',
    runtime_name);

  IF db_name = 'shop_catalog' THEN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'catalog_platform_mapping_runtime') THEN
      CREATE ROLE catalog_platform_mapping_runtime NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS;
    ELSE
      ALTER ROLE catalog_platform_mapping_runtime NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS;
    END IF;
    GRANT catalog_platform_mapping_runtime TO catalog_runtime;
    IF to_regclass('public.platform_category_mappings') IS NOT NULL THEN
      REVOKE INSERT, UPDATE, DELETE ON TABLE platform_category_mappings FROM catalog_runtime;
      GRANT SELECT ON TABLE platform_category_mappings TO catalog_runtime;
      GRANT USAGE ON SCHEMA public TO catalog_platform_mapping_runtime;
      GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE platform_category_mappings TO catalog_platform_mapping_runtime;
    END IF;
  END IF;
END $$;
