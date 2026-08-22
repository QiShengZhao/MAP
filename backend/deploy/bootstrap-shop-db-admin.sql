-- One-time bootstrap for an existing volume whose *_runtime account is still
-- the initial superuser/database owner. Run manually as that old superuser,
-- then disconnect and reconnect as *_admin before running
-- upgrade-shop-db-runtime-role.sql.
--
-- psql "$CATALOG_DATABASE_URL_ADMIN_PSQL" \
--   -v db_name=shop_catalog -v admin_role=catalog_admin \
--   -v runtime_role=catalog_runtime \
--   -v admin_password="$CATALOG_DB_ADMIN_PASSWORD" \
--   -f backend/deploy/bootstrap-shop-db-admin.sql
--
-- This script only creates the migration owner and transfers database
-- ownership. It intentionally does not alter the runtime role or application
-- object ownership, so it cannot lock the running app out mid-step.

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
\if :{?admin_password}
\else
  \echo 'ERROR: -v admin_password=... is required'
  \quit 2
\endif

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

SELECT (session_user = :'runtime_role' OR rolsuper) AS bootstrap_session_allowed
FROM pg_roles WHERE rolname = session_user\gset
\if :bootstrap_session_allowed
\else
  \echo 'ERROR: run bootstrap as the existing runtime role or a superuser'
  \quit 2
\endif

SELECT format(
  'CREATE ROLE %I LOGIN PASSWORD %L SUPERUSER CREATEDB CREATEROLE INHERIT',
  :'admin_role', :'admin_password')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'admin_role')\gexec
SELECT format('ALTER ROLE %I SUPERUSER CREATEDB CREATEROLE INHERIT', :'admin_role')\gexec
SELECT format('ALTER DATABASE %I OWNER TO %I', :'db_name', :'admin_role')\gexec

SELECT ((SELECT pg_get_userbyid(datdba) FROM pg_database
         WHERE datname = current_database()) = :'admin_role')
  AS admin_database_owner\gset
\if :admin_database_owner
\else
  \echo 'ERROR: database owner transfer did not complete'
  \quit 2
\endif

\echo 'bootstrap admin created; reconnect as admin and run upgrade-shop-db-runtime-role.sql'
