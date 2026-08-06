"""Fail fast when PostgreSQL tenant RLS can be bypassed."""
import os
import uuid

import psycopg2


def main() -> None:
    url = os.environ.get(
        "RLS_DATABASE_URL",
        "postgresql://agent_runtime:agent_runtime@localhost:5432/agent_platform",
    )
    tenant_a = f"rls-a-{uuid.uuid4().hex[:8]}"
    tenant_b = f"rls-b-{uuid.uuid4().hex[:8]}"
    workspace_a = str(uuid.uuid4())
    workspace_b = str(uuid.uuid4())

    with psycopg2.connect(url) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT set_config('app.is_service', 'true', false)")
            cur.execute(
                "INSERT INTO tenants (id, name, slug, plan, settings, created_at) "
                "VALUES (%s, 'RLS A', %s, 'free', '{}', now()), "
                "(%s, 'RLS B', %s, 'free', '{}', now())",
                (tenant_a, tenant_a, tenant_b, tenant_b),
            )
            cur.execute(
                "INSERT INTO workspaces (id, tenant_id, name, created_at) "
                "VALUES (%s, %s, 'A', now()), (%s, %s, 'B', now())",
                (workspace_a, tenant_a, workspace_b, tenant_b),
            )
        conn.commit()

        with conn.cursor() as cur:
            cur.execute("RESET app.is_service")
            cur.execute("RESET app.tenant_id")
            cur.execute("SELECT count(*) FROM workspaces")
            assert cur.fetchone()[0] == 0, "missing tenant context exposed rows"

            cur.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant_a,))
            cur.execute("SELECT tenant_id FROM workspaces")
            assert cur.fetchall() == [(tenant_a,)], "tenant read isolation failed"

            try:
                cur.execute(
                    "INSERT INTO workspaces "
                    "(id, tenant_id, name, created_at) VALUES (%s, %s, 'bad', now())",
                    (str(uuid.uuid4()), tenant_b),
                )
            except psycopg2.errors.InsufficientPrivilege:
                conn.rollback()
            else:
                raise AssertionError("tenant write isolation failed")

        with conn.cursor() as cur:
            cur.execute(
                "SELECT count(*) FROM pg_class "
                "WHERE relrowsecurity AND NOT relforcerowsecurity "
                "AND relnamespace = 'public'::regnamespace")
            assert cur.fetchone()[0] == 0, "RLS is enabled but not forced"

            # 上面那条只看「开了 RLS 但没 FORCE」的表——完全没开 RLS 的表
            # 压根不进这个计数，于是漏配的新租户表能一路绿灯。这里正面点名：
            # 凡是带 tenant_id 的表，都必须 enabled + forced + 有隔离策略。
            cur.execute("""
                SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity,
                       (SELECT count(*) FROM pg_policy p
                        WHERE p.polrelid = c.oid AND p.polname = 'tenant_isolation')
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public' AND c.relkind = 'r'
                  AND EXISTS (SELECT 1 FROM information_schema.columns col
                              WHERE col.table_schema = 'public'
                                AND col.table_name = c.relname
                                AND col.column_name = 'tenant_id')
                ORDER BY c.relname
            """)
            rows = cur.fetchall()
            assert rows, "no tenant tables found — schema did not migrate"
            unprotected = [
                f"{name}(enabled={enabled}, forced={forced}, policies={policies})"
                for name, enabled, forced, policies in rows
                if not (enabled and forced and policies)
            ]
            assert not unprotected, (
                "tenant tables without forced RLS: " + ", ".join(unprotected)
                + " — 新建租户表后需要重跑 RLS_SQL（见 migration 0027）")
            print(f"checked {len(rows)} tenant tables")

    print("PostgreSQL RLS isolation verified")


if __name__ == "__main__":
    main()
