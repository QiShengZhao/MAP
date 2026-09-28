"""Isolated real PostgreSQL/Redis and native owner HTTP services.

No fake transports, inherited application credentials or production data.
This is local integration evidence, not a production deployment receipt.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time

import httpx
import pytest
from sqlalchemy import create_engine, text

from integration.six_blocks.wiring import registered_connector_owner_env


ROOT = Path(__file__).resolve().parents[2]
PG_BIN = Path(os.environ.get("SIX_BLOCK_PG_BIN", "/opt/homebrew/opt/postgresql@15/bin"))
OWNERS = ("catalog", "order", "support", "erp", "identity", "thor")


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture(scope="module")
def live_commerce(tmp_path_factory):
    # PostgreSQL Unix socket paths are limited to 107 bytes on macOS.
    directory = Path(tempfile.mkdtemp(prefix="six-real-", dir="/private/tmp"))
    pg_port, redis_port = free_port(), free_port()
    base_env = {key: os.environ[key] for key in ("PATH", "LANG", "LC_ALL", "TMPDIR") if key in os.environ}
    base_env.update(PYTHONPATH=str(ROOT), PYTHONWARNINGS="ignore", ENV="dev",
                    COMMERCE_NACOS_ENABLED="false", NACOS_ENABLED="false",
                    DB_ALLOW_SHARED_FALLBACK="false")
    redis_bin = shutil.which("redis-server")
    assert redis_bin, "Real Redis server is required; no fake Redis fallback"
    pg_image = os.environ.get("SIX_BLOCK_POSTGRES_IMAGE", "")
    assert pg_image in {"", "postgres:16"}, "only the explicit supported PostgreSQL 16 fixture image is allowed"
    if not pg_image:
        assert (PG_BIN / "initdb").is_file(), "PostgreSQL 15 is required for native fixture mode"
    container_name = "six-block-" + secrets.token_hex(8)
    container_started = False
    processes, streams = [], []
    pg_started = False
    engines = []

    def run(args, env=None):
        result = subprocess.run(args, cwd=directory, env=env or base_env,
                                capture_output=True, text=True, timeout=60)
        assert result.returncode == 0, result.stdout[-5000:] + result.stderr[-5000:]
        return result

    def start(args, name, env):
        stream = (directory / f"{name}.log").open("w")
        streams.append(stream)
        process = subprocess.Popen(args, cwd=directory, env=env,
                                   stdout=stream, stderr=subprocess.STDOUT)
        processes.append(process)
        return process

    def wait_http(name, url, process):
        deadline = time.monotonic() + 20
        with httpx.Client(trust_env=False, timeout=1) as client:
            while time.monotonic() < deadline:
                assert process.poll() is None, (directory / f"{name}.log").read_text()[-6000:]
                try:
                    if client.get(url + "/healthz").status_code == 200:
                        return
                except httpx.HTTPError:
                    pass
                time.sleep(0.05)
        pytest.fail(f"{name} HTTP startup failed: " + (directory / f"{name}.log").read_text()[-6000:])

    try:
        if pg_image:
            # Explicit alternative real PostgreSQL backend, never an implicit
            # fallback. Reuse a cached production-major image without pulling.
            run(["docker", "run", "--detach", "--rm", "--pull=never", "--name", container_name,
                 "-e", "POSTGRES_USER=six_real_admin", "-e", "POSTGRES_HOST_AUTH_METHOD=trust",
                 "-p", f"127.0.0.1:{pg_port}:5432", pg_image,
                 "-c", "max_locks_per_transaction=512"])
            container_started = True
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                ready = subprocess.run(["docker", "exec", container_name, "pg_isready", "-h", "127.0.0.1", "-U", "six_real_admin"],
                                       capture_output=True, timeout=5)
                if ready.returncode == 0:
                    break
                time.sleep(0.1)
            assert ready.returncode == 0, "real PostgreSQL fixture container never became ready"
        else:
            run([str(PG_BIN / "initdb"), "-D", str(directory / "pgdata"),
                 "-U", "six_real_admin", "-A", "trust", "--no-locale", "-E", "UTF8"])
            run([str(PG_BIN / "pg_ctl"), "-D", str(directory / "pgdata"),
                 "-l", str(directory / "postgres.log"), "-o",
                 f"-h 127.0.0.1 -p {pg_port} -k {directory} -c max_locks_per_transaction=512", "-w", "start"])
            pg_started = True
        start([redis_bin, "--bind", "127.0.0.1", "--port", str(redis_port),
               "--save", "", "--appendonly", "no", "--dir", str(directory)], "redis", base_env)
        import redis
        redis_client = redis.Redis(host="127.0.0.1", port=redis_port, socket_timeout=1)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                if redis_client.ping():
                    break
            except redis.RedisError:
                time.sleep(0.05)
        assert redis_client.ping()
        admin_base = f"postgresql+psycopg2://six_real_admin@127.0.0.1:{pg_port}"
        cluster = create_engine(admin_base + "/postgres", isolation_level="AUTOCOMMIT")
        engines.append(cluster)
        with cluster.connect() as connection:
            postgres_version = connection.scalar(text("SHOW server_version_num"))
            for owner in OWNERS:
                connection.exec_driver_sql(f'CREATE DATABASE "six_real_{owner}"')
                role = "agent_runtime" if owner == "thor" else ("commerce_identity_runtime" if owner == "identity" else f"{owner}_runtime")
                connection.exec_driver_sql(f'CREATE ROLE "{role}" LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION NOINHERIT')
            connection.exec_driver_sql("CREATE ROLE catalog_platform_mapping_runtime NOLOGIN NOSUPERUSER NOBYPASSRLS")
            connection.exec_driver_sql("GRANT catalog_platform_mapping_runtime TO catalog_runtime")
        sync_urls = {owner: admin_base + f"/six_real_{owner}" for owner in OWNERS}
        admin_urls = {owner: url.replace("+psycopg2", "+asyncpg") for owner, url in sync_urls.items()}
        for group in (("catalog", "support"), ("order", "erp")):
            release_env = {**base_env, **{f"{owner.upper()}_DATABASE_ADMIN_URL": admin_urls[owner] for owner in group}}
            run([sys.executable, "-m", "MAPstore.scripts.commerce_release", "apply-and-verify", "--owners", *group], release_env)
        run([sys.executable, "-m", "alembic", "-c", str(ROOT / "MAPstore/identity/alembic.ini"), "upgrade", "head"],
            {**base_env, "COMMERCE_IDENTITY_DATABASE_URL": admin_urls["identity"]})
        run([sys.executable, "-m", "alembic", "-c", str(ROOT / "thor/alembic.ini"), "upgrade", "head"],
            {**base_env, "DATABASE_URL": admin_urls["thor"]})

        from MAPstore.identity import models
        from MAPstore.identity.passwords import hash_password
        identity_engine = create_engine(sync_urls["identity"])
        engines.append(identity_engine)
        with identity_engine.begin() as connection:
            connection.execute(models.Tenant.__table__.insert(), [
                {"id": "self-store", "name": "Fixture self store", "slug": "platform", "commerce_kind": "self_operated", "settings": {}},
                {"id": "merchant-1", "name": "Fixture merchant", "slug": "merchant-one", "commerce_kind": "merchant", "settings": {}}])
            connection.execute(models.User.__table__.insert(), [
                {"id": "manager", "email": "manager@example.com", "password_hash": hash_password("Fixture-password-123"), "display_name": "Fixture manager", "is_commerce_admin": True},
                {"id": "self-operator", "email": "operator@example.com", "password_hash": hash_password("Fixture-password-123"), "display_name": "Fixture self operator", "is_commerce_admin": False},
                {"id": "merchant-user", "email": "merchant@example.com", "password_hash": hash_password("Fixture-password-123"), "display_name": "Fixture merchant", "is_commerce_admin": False}])
            connection.execute(models.TenantMember.__table__.insert(), [
                {"id": "manager-member", "tenant_id": "self-store", "user_id": "manager", "role": "owner"},
                {"id": "merchant-member", "tenant_id": "merchant-1", "user_id": "merchant-user", "role": "owner"}])
            connection.exec_driver_sql("GRANT USAGE ON SCHEMA public TO commerce_identity_runtime")
            connection.exec_driver_sql("GRANT SELECT,INSERT,UPDATE,DELETE ON ALL TABLES IN SCHEMA public TO commerce_identity_runtime")
            connection.exec_driver_sql("REVOKE UPDATE,DELETE,TRUNCATE ON identity_admin_audit FROM commerce_identity_runtime")
        ports = {name: free_port() for name in ("identity", "catalog", "order", "support", "erp", "gateway")}
        urls = {name: f"http://127.0.0.1:{port}" for name, port in ports.items()}
        runtime_env = {**base_env, "COMMERCE_AUTH_MODE": "commerce",
            "COMMERCE_INTERNAL_TOKEN": secrets.token_urlsafe(48),
            "COMMERCE_REDIS_URL": f"redis://127.0.0.1:{redis_port}/0",
            "COMMERCE_JWT_ACTIVE_KID": "six-real",
            "COMMERCE_JWT_KEYS": json.dumps({"six-real": secrets.token_urlsafe(48)}),
            "COMMERCE_OTP_PEPPER": secrets.token_urlsafe(48),
            "COMMERCE_PLATFORM_TENANT_ID": "self-store",
            "COMMERCE_REQUIRE_EMAIL_CODE": "true",
            "COMMERCE_SMTP_HOST": "", "COMMERCE_SMTP_FROM": "",
            "COMMERCE_SIGNAL_PROVENANCE": "{}",
            "COMMERCE_SIGNAL_CONNECTORS": "{}", "COMMERCE_OUTCOME_CONNECTORS": "{}",
            "COMMERCE_IDENTITY_DATABASE_URL": admin_urls["identity"].replace("six_real_admin@", "commerce_identity_runtime@"),
            "COMMERCE_IDENTITY_URL": urls["identity"],
            "COMMERCE_CATALOG_SERVICE_URL": urls["catalog"],
            "COMMERCE_ORDER_SERVICE_URL": urls["order"],
            "COMMERCE_ERP_SERVICE_URL": urls["erp"],
            **{f"COMMERCE_{name.upper()}_URL": url for name, url in urls.items() if name != "gateway"}}
        runtime_urls = {owner: url.replace("six_real_admin@", f"{owner}_runtime@") for owner, url in admin_urls.items() if owner not in {"identity", "thor"}}
        runtime_env.update(registered_connector_owner_env(secrets.token_urlsafe(48), secrets.token_urlsafe(48)))
        for name in ("identity", "catalog", "order", "support", "erp", "gateway"):
            role_env = {**runtime_env, "SERVICE_ROLE": name}
            if name in runtime_urls:
                role_env[f"{name.upper()}_DATABASE_URL"] = runtime_urls[name]
            module = "MAPstore.identity.app" if name == "identity" else (
                "MAPstore.gateway.app" if name == "gateway" else f"MAPstore.services.shop_{name}.main")
            process = start([sys.executable, "-m", "uvicorn", module + ":app", "--host", "127.0.0.1", "--port", str(ports[name]), "--no-access-log"], name, role_env)
            wait_http(name, urls[name], process)
        with httpx.Client(base_url=urls["gateway"], timeout=8, trust_env=False) as client:
            yield {"env": runtime_env, "urls": urls, "sync_urls": sync_urls,
                   "admin_urls": admin_urls, "runtime_urls": runtime_urls,
                   "client": client, "directory": directory,
                   "postgres_backend": "docker" if pg_image else "native", "postgres_version": postgres_version}
    finally:
        for process in reversed(processes):
            if process.poll() is None:
                process.terminate()
        for process in reversed(processes):
            try:
                process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=3)
        for stream in streams:
            stream.close()
        for engine in engines:
            engine.dispose()
        if pg_started:
            subprocess.run([str(PG_BIN / "pg_ctl"), "-D", str(directory / "pgdata"), "-m", "immediate", "-w", "stop"],
                           capture_output=True, timeout=15, check=True)
        if container_started:
            # Only this fixture's randomized container is removed. No user
            # container, shared database or host IPC resource is touched.
            subprocess.run(["docker", "stop", "--time", "5", container_name],
                           capture_output=True, timeout=15, check=True)
