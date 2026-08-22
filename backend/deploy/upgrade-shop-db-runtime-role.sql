-- Controlled one-database role cutover. NEVER run automatically from an app.
-- Run as the dedicated *_admin SUPERUSER, once per database, for example:
--
-- psql "$CATALOG_DATABASE_URL_ADMIN_PSQL" \
--   -v db_name=shop_catalog -v admin_role=catalog_admin \
--   -v runtime_role=catalog_runtime \
--   -v runtime_password="$CATALOG_RUNTIME_PASSWORD" \
--   -f backend/deploy/upgrade-shop-db-runtime-role.sql
--
-- asyncpg URLs use postgresql+asyncpg://; psql needs the equivalent
-- postgresql:// URL (the *_DATABASE_ADMIN_URL values document the same
-- credentials). This script never drops data or roles.

\set ON_ERROR_STOP on

\if :{?db_name}
\else
  \echo 'ERROR: -v db_name=shop_catalog|shop_order|shop_support|shop_erp is required'
  \quit 2
\endif
\if :{?admin_role}
\else
  \echo 'ERROR: -v admin_role=<domain>_admin is required'
  \quit 2
\endif
\if :{?runtime_role}
\else
  \echo 'ERROR: -v runtime_role=<domain>_runtime is required'
  \quit 2
\endif
\if :{?runtime_password}
\else
  \echo 'ERROR: -v runtime_password=... is required for runtime creation/rotation'
  \quit 2
\endif
-- Refuse an accidental platform/unknown database invocation.
SELECT (:'db_name', :'admin_role', :'runtime_role') IN (
  ('shop_catalog', 'catalog_admin', 'catalog_runtime'),
  ('shop_order', 'order_admin', 'order_runtime'),
  ('shop_support', 'support_admin', 'support_runtime'),
  ('shop_erp', 'erp_admin', 'erp_runtime')) AS allowed_database\gset
\if :allowed_database
\else
  \echo 'ERROR: database/role tuple is not an allowed shop mapping'
  \quit 2
\endif

-- This script must be run in a fresh session logged in as the admin role.
-- PostgreSQL role switching does not grant the target role's superuser powers,
-- so switching from the old runtime session is deliberately rejected. For an
-- old volume, run bootstrap-shop-db-admin.sql once, reconnect as admin, then
-- run this script.
SELECT (session_user = :'admin_role') AS admin_session_required\gset
\if :admin_session_required
\else
  \echo 'ERROR: reconnect as the dedicated admin role before upgrade'
  \quit 2
\endif
SELECT EXISTS (
  SELECT 1 FROM pg_roles WHERE rolname = :'admin_role' AND rolsuper)
  AS admin_superuser_required\gset
\if :admin_superuser_required
\else
  \echo 'ERROR: admin role must be SUPERUSER for migration only'
  \quit 2
\endif

-- The first role created in a fresh PostgreSQL cluster is often OID 10. It
-- cannot be downgraded. Preserve it as a disabled bootstrap role and create a
-- new ordinary runtime login with the original application name. If the
-- replacement already exists, this block is a no-op and rerunning is safe.
SELECT EXISTS (
  SELECT 1 FROM pg_authid
  WHERE oid = 10 AND rolname = :'runtime_role' AND rolsuper
) AS oid10_runtime\gset
\if :oid10_runtime
  SELECT format('ALTER ROLE %I RENAME TO %I', :'runtime_role',
                :'runtime_role' || '_bootstrap')\gexec
  SELECT format('ALTER ROLE %I NOLOGIN', :'runtime_role' || '_bootstrap')\gexec
  SELECT format(
    'CREATE ROLE %I LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS',
    :'runtime_role', :'runtime_password')\gexec
\else
  SELECT EXISTS (
    SELECT 1 FROM pg_roles WHERE rolname = :'runtime_role'
  ) AS runtime_exists\gset
  \if :runtime_exists
  \else
    SELECT format(
      'CREATE ROLE %I LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS',
      :'runtime_role', :'runtime_password')\gexec
  \endif
\endif

-- Keep the database owner/admin separate from the runtime login. The database
-- owner transfer must happen before runtime is downgraded. Do not perform a
-- database-wide ownership transfer here: init superusers may own objects
-- required by the database system. Only public application objects below are
-- transferred, and every statement is idempotent.
SELECT format('ALTER DATABASE %I OWNER TO %I', :'db_name', :'admin_role')\gexec

-- public schema itself (only when runtime owns it; otherwise leave the
-- distribution/system owner untouched).
SELECT format('ALTER SCHEMA %I OWNER TO %I', n.nspname, :'admin_role')
FROM pg_namespace n
WHERE n.nspname = 'public'
  AND n.nspowner IN (SELECT oid FROM pg_roles
                     WHERE rolname IN (:'runtime_role', :'runtime_role' || '_bootstrap'))\gexec

-- Tables, partitioned tables, views, materialized views, and foreign tables.
SELECT format(
  CASE c.relkind
    WHEN 'v' THEN 'ALTER VIEW %I.%I OWNER TO %I'
    WHEN 'm' THEN 'ALTER MATERIALIZED VIEW %I.%I OWNER TO %I'
    WHEN 'f' THEN 'ALTER FOREIGN TABLE %I.%I OWNER TO %I'
    ELSE 'ALTER TABLE %I.%I OWNER TO %I'
  END,
  n.nspname, c.relname, :'admin_role')
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'public'
  AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
  AND c.relowner IN (SELECT oid FROM pg_roles
                     WHERE rolname IN (:'runtime_role', :'runtime_role' || '_bootstrap'))\gexec

-- Sequences (including serial/identity sequences not covered by table ALTER).
SELECT format('ALTER SEQUENCE %I.%I OWNER TO %I', n.nspname, c.relname, :'admin_role')
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'public' AND c.relkind = 'S'
  AND c.relowner IN (SELECT oid FROM pg_roles
                     WHERE rolname IN (:'runtime_role', :'runtime_role' || '_bootstrap'))\gexec

-- Functions/procedures owned by runtime in the application schema.
SELECT format('ALTER FUNCTION %I.%I(%s) OWNER TO %I', n.nspname, p.proname,
              pg_get_function_identity_arguments(p.oid), :'admin_role')
FROM pg_proc p
JOIN pg_namespace n ON n.oid = p.pronamespace
WHERE n.nspname = 'public'
  AND p.proowner IN (SELECT oid FROM pg_roles
                     WHERE rolname IN (:'runtime_role', :'runtime_role' || '_bootstrap'))\gexec

-- User-defined domains/enums. Composite row types (typrelid != 0) follow
-- their table owner and are intentionally excluded from this statement.
SELECT format('ALTER TYPE %I.%I OWNER TO %I', n.nspname, t.typname, :'admin_role')
FROM pg_type t
JOIN pg_namespace n ON n.oid = t.typnamespace
WHERE n.nspname = 'public' AND t.typrelid = 0
  AND t.typtype IN ('d', 'e')
  AND t.typowner IN (SELECT oid FROM pg_roles
                     WHERE rolname IN (:'runtime_role', :'runtime_role' || '_bootstrap'))\gexec

-- Runtime can operate application tables only; it cannot create roles,
-- databases, schemas, bypass RLS, or inherit broader privileges.
SELECT format(
  'ALTER ROLE %I NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS',
  :'runtime_role')\gexec

GRANT CONNECT ON DATABASE :"db_name" TO :"runtime_role";
GRANT USAGE ON SCHEMA public TO :"runtime_role";
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public
  TO :"runtime_role";
GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA public
  TO :"runtime_role";

-- Future migrations run as *_admin and retain ownership of newly created
-- objects; runtime receives only the same data-plane grants.
SELECT format(
  'ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO %I',
  :'admin_role', :'runtime_role')\gexec
SELECT format(
  'ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA public GRANT USAGE, SELECT, UPDATE ON SEQUENCES TO %I',
  :'admin_role', :'runtime_role')\gexec

-- Validate runtime flags, database ownership, and tenant RLS before declaring
-- success. psql does not safely interpolate :variables inside a dollar-quoted
-- PL/pgSQL body, so generate the body with format() and execute it via
-- \gexec. A failure raises from the generated DO block and ON_ERROR_STOP
-- prevents the success message below.
SELECT format($fmt$
DO $do$
DECLARE bad text;
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_authid
    WHERE rolname = %L
      AND oid <> 10 AND rolcanlogin = true
      AND rolsuper = false AND rolbypassrls = false
      AND rolcreaterole = false AND rolcreatedb = false
      AND rolinherit = false
  ) THEN
    RAISE EXCEPTION 'runtime role flags are not restricted';
  END IF;

  IF (SELECT pg_get_userbyid(datdba) FROM pg_database
      WHERE datname = current_database()) <> %L THEN
    RAISE EXCEPTION 'database owner is not the admin role';
  END IF;

  SELECT string_agg(c.relname, ', ' ORDER BY c.relname) INTO bad
  FROM pg_class c
  JOIN pg_namespace n ON n.oid = c.relnamespace
  WHERE n.nspname = 'public' AND c.relkind = 'r'
    AND EXISTS (
      SELECT 1 FROM information_schema.columns col
      WHERE col.table_schema = 'public' AND col.table_name = c.relname
        AND col.column_name = 'tenant_id'
    )
    AND (NOT c.relrowsecurity OR NOT c.relforcerowsecurity OR NOT EXISTS (
      SELECT 1 FROM pg_policies p
      WHERE p.schemaname = 'public' AND p.tablename = c.relname
        AND p.policyname = 'tenant_isolation'
    ));
  IF bad IS NOT NULL THEN
    RAISE EXCEPTION 'tenant RLS is incomplete';
  END IF;
END $do$;
$fmt$, :'runtime_role', :'admin_role')\gexec

\echo 'shop database runtime-role cutover verified'
