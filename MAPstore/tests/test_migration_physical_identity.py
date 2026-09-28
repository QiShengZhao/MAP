"""Live physical DB checks; never uses configured application DBs.

COMMERCE_TEST_POSTGRES_IMAGE=postgres:16 explicitly selects cached Docker PG16
for both clusters. Otherwise APP_TEST_PG_BIN selects the native binary directory.
"""
from contextlib import contextmanager
from pathlib import Path
import getpass
import os
import select as socket_select
import socket
import socketserver
import subprocess
import tempfile
import threading
import time
from uuid import uuid4

import pytest
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import create_async_engine

from MAPstore.identity.migrate import IdentityMigrationError, _require_distinct_connections


@pytest.mark.parametrize("alias_kind", ["uri", "symlink", "hardlink"])
async def test_connected_sqlite_file_aliases_are_not_distinct(tmp_path, alias_kind):
    database_file = tmp_path / "database.db"
    source = create_async_engine(f"sqlite+aiosqlite:///{database_file}")
    async with source.begin() as db:
        await db.execute(text("CREATE TABLE fixture (id INTEGER)"))
    if alias_kind == "uri":
        url = f"sqlite+aiosqlite:///file:{database_file}?uri=true"
    else:
        alias_file = tmp_path / f"{alias_kind}.db"
        if alias_kind == "symlink":
            alias_file.symlink_to(database_file)
        else:
            alias_file.hardlink_to(database_file)
        url = f"sqlite+aiosqlite:///{alias_file}"
    alias = create_async_engine(url)
    try:
        async with source.connect() as a, alias.connect() as b:
            with pytest.raises(IdentityMigrationError, match="distinct"):
                await _require_distinct_connections(a, b)
    finally:
        await source.dispose()
        await alias.dispose()


async def test_distinct_sqlite_files_with_identical_data_are_independent(tmp_path):
    engines = [create_async_engine(f"sqlite+aiosqlite:///{tmp_path / name}") for name in ("a.db", "b.db")]
    try:
        for engine in engines:
            async with engine.begin() as db:
                await db.execute(text("CREATE TABLE fixture (id INTEGER)"))
        async with engines[0].connect() as a, engines[1].connect() as b:
            await _require_distinct_connections(a, b)
    finally:
        for engine in engines:
            await engine.dispose()


async def test_sqlite_without_physical_file_identity_fails_closed():
    engines = [create_async_engine("sqlite+aiosqlite:///:memory:") for _ in range(2)]
    try:
        async with engines[0].connect() as a, engines[1].connect() as b:
            with pytest.raises(IdentityMigrationError, match="physical"):
                await _require_distinct_connections(a, b)
    finally:
        for engine in engines:
            await engine.dispose()


async def test_physical_identity_stat_failure_is_secret_free(tmp_path, monkeypatch):
    engines = [create_async_engine(f"sqlite+aiosqlite:///{tmp_path / name}") for name in ("a.db", "b.db")]
    try:
        async with engines[0].connect() as a, engines[1].connect() as b:
            def unavailable(*_args, **_kwargs):
                raise PermissionError("sensitive-physical-file-path")
            with monkeypatch.context() as patch:
                patch.setattr(Path, "stat", unavailable)
                with pytest.raises(IdentityMigrationError, match="physical") as failure:
                    await _require_distinct_connections(a, b)
            assert "sensitive-physical-file-path" not in str(failure.value)
    finally:
        for engine in engines:
            await engine.dispose()


async def test_unsupported_connected_backend_cannot_skip_identity_validation(tmp_path, monkeypatch):
    engines = [create_async_engine(f"sqlite+aiosqlite:///{tmp_path / name}") for name in ("a.db", "b.db")]
    try:
        async with engines[0].connect() as a, engines[1].connect() as b:
            with monkeypatch.context() as patch:
                patch.setattr(b.dialect, "name", "unsupported")
                with pytest.raises(IdentityMigrationError, match="unsupported"):
                    await _require_distinct_connections(a, b)
    finally:
        for engine in engines:
            await engine.dispose()


async def test_selected_physical_fixture_preserves_real_socket_alias_and_cleanup(monkeypatch):
    image = os.environ.get("COMMERCE_TEST_POSTGRES_IMAGE")
    binaries = Path(os.environ.get("APP_TEST_PG_BIN", "/opt/homebrew/opt/postgresql@15/bin"))
    original_run = subprocess.run
    created = []
    native_initdb = []

    def require_selected_backend(command, *args, **kwargs):
        if image:
            assert Path(command[0]).name != "initdb", "Docker opt-in must not initialize native PostgreSQL"
        elif Path(command[0]).name == "initdb":
            assert command[0] == str(binaries / "initdb")
            native_initdb.append(command[0])
        if command[:2] == ["docker", "create"]:
            assert image == "postgres:16" and "--pull=never" in command and image in command
            assert command[command.index("--publish") + 1] == "127.0.0.1::5432"
        result = original_run(command, *args, **kwargs)
        if command[:2] == ["docker", "create"] and result.returncode == 0:
            created.append(result.stdout.strip())
        return result

    monkeypatch.setattr(subprocess, "run", require_selected_backend)
    fixture = isolated_physical_postgresql.__wrapped__()
    try:
        values = next(fixture)
        user, port, _directory = values
        engine = create_async_engine(f"postgresql+asyncpg://{user}@127.0.0.1:{port}/postgres")
        try:
            async with engine.connect() as db:
                version = int(await db.scalar(text("SHOW server_version_num")))
                if image:
                    assert 160000 <= version < 170000
                else:
                    assert version >= 150000
            await test_postgresql_localhost_and_socket_aliases_are_not_distinct(values)
        finally:
            await engine.dispose()
    finally:
        fixture.close()
    if image:
        assert not native_initdb and len(created) == 1
        gone = original_run(["docker", "inspect", created[0]], capture_output=True, text=True, timeout=10)
        assert gone.returncode == 1 and f"no such object: {created[0]}" in gone.stderr.lower()
    else:
        assert not created and len(native_initdb) == 1
        assert not Path(values[2]).exists()


@pytest.mark.parametrize("configured", [False, True])
def test_native_physical_fixture_uses_app_test_pg_bin(tmp_path, monkeypatch, configured):
    default = Path("/opt/homebrew/opt/postgresql@15/bin")
    expected = tmp_path / "ci-pg16-bin" if configured else default
    monkeypatch.delenv("COMMERCE_TEST_POSTGRES_IMAGE", raising=False)
    monkeypatch.delenv("APP_TEST_PG_BIN", raising=False)
    if configured:
        monkeypatch.setenv("APP_TEST_PG_BIN", str(expected))
    original_is_file = Path.is_file
    monkeypatch.setattr(Path, "is_file", lambda path:
                        True if path in {default / "initdb", expected / "initdb"} else original_is_file(path))

    class NativeCommandObserved(Exception):
        pass

    def inspect_without_starting(command, **_kwargs):
        assert command[0] == str(expected / "initdb")
        assert "--auth=trust" in command and "--encoding=UTF8" in command
        raise NativeCommandObserved

    monkeypatch.setattr(subprocess, "run", inspect_without_starting)
    for _ in range(2):  # The same constructor is used for both independent clusters.
        with pytest.raises(NativeCommandObserved):
            with _physical_postgresql_cluster():
                pytest.fail("the path-selection unit test must not start a real server")


def test_physical_fixture_uses_portable_short_socket_directory(monkeypatch):
    original_directory = tempfile.TemporaryDirectory
    directories = []

    class DirectoryObserved(Exception):
        pass

    def observe_directory(**kwargs):
        assert kwargs["dir"] == "/tmp", "the fixture must not require macOS-only /private/tmp"
        directory = original_directory(**kwargs)
        directories.append(directory.name)
        return directory

    def stop_before_server_setup():
        raise DirectoryObserved

    monkeypatch.setattr(tempfile, "TemporaryDirectory", observe_directory)
    monkeypatch.setattr(getpass, "getuser", stop_before_server_setup)
    with pytest.raises(DirectoryObserved):
        with _physical_postgresql_cluster():
            pytest.fail("the directory portability test must not start a server")
    assert len(directories) == 1 and not Path(directories[0]).exists()


def _pg_command(*command, timeout=60):
    result = subprocess.run([str(argument) for argument in command], capture_output=True,
                            text=True, timeout=timeout)
    assert result.returncode == 0, result.stdout + result.stderr
    return result


@contextmanager
def _unix_socket_to_loopback(directory, port):
    """Raw transport bridge: Docker Desktop cannot share AF_UNIX across kernels."""
    class Forward(socketserver.BaseRequestHandler):
        def handle(self):
            with socket.create_connection(("127.0.0.1", port), timeout=5) as remote:
                remote.settimeout(None)
                peers = {self.request:remote, remote:self.request}
                while True:
                    readable, _, _ = socket_select.select(list(peers), [], [], 5)
                    for connection in readable:
                        chunk = connection.recv(65536)
                        if not chunk:
                            return
                        peers[connection].sendall(chunk)

    path = str(Path(directory) / f".s.PGSQL.{port}")
    server = socketserver.ThreadingUnixStreamServer(path, Forward)
    server.daemon_threads = True
    worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval":0.1}, daemon=True)
    worker.start()
    try:
        yield
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=5)
        assert not worker.is_alive(), "owned PostgreSQL socket bridge did not stop"


@contextmanager
def _docker_physical_cluster(directory, user, image):
    assert image == "postgres:16", "physical identity Docker opt-in supports only postgres:16"
    token = uuid4().hex
    label = "map.physical-identity-fixture"
    container = _pg_command(
        "docker", "create", "--pull=never", "--name", "commerce-physical-" + token,
        "--label", label + "=" + token,
        "--env", "POSTGRES_HOST_AUTH_METHOD=trust", "--env", "POSTGRES_USER=" + user,
        "--env", "POSTGRES_DB=postgres", "--env", "POSTGRES_INITDB_ARGS=--encoding=UTF8 --no-locale",
        "--publish", "127.0.0.1::5432", "--tmpfs", "/var/lib/postgresql/data:rw", image,
    ).stdout.strip()
    assert len(container) == 64 and all(char in "0123456789abcdef" for char in container)
    try:
        _pg_command("docker", "start", container)
        deadline = time.monotonic() + 45
        while True:
            ready = subprocess.run(["docker", "exec", container, "pg_isready", "-q", "-h", "127.0.0.1",
                                    "-U", user, "-d", "postgres"], capture_output=True, timeout=5)
            if ready.returncode == 0:
                break
            assert time.monotonic() < deadline, "owned Docker PostgreSQL 16 did not become ready"
            time.sleep(0.1)
        binding = _pg_command("docker", "port", container, "5432/tcp").stdout.strip()
        assert binding.startswith("127.0.0.1:") and "\n" not in binding, binding
        port = int(binding.rsplit(":", 1)[1])
        assert 0 < port <= 65535

        def execute(sql):
            return _pg_command("docker", "exec", container, "psql", "-h", "127.0.0.1", "-U", user,
                               "-d", "postgres", "-v", "ON_ERROR_STOP=1", "-c", sql)

        with _unix_socket_to_loopback(directory, port):
            yield port, execute
    finally:
        ownership = _pg_command("docker", "inspect", container, "--format",
                                '{{index .Config.Labels "map.physical-identity-fixture"}}').stdout.strip()
        assert ownership == token, "refuse cleanup of an unowned physical identity container"
        _pg_command("docker", "rm", "--force", "--volumes", container)


@contextmanager
def _physical_postgresql_cluster():
    with tempfile.TemporaryDirectory(prefix="migration-physical-pg-", dir="/tmp") as directory:
        user = getpass.getuser()
        image = os.environ.get("COMMERCE_TEST_POSTGRES_IMAGE")
        if image:
            with _docker_physical_cluster(directory, user, image) as (port, execute):
                yield user, port, directory, execute
            return
        binaries = Path(os.environ.get("APP_TEST_PG_BIN", "/opt/homebrew/opt/postgresql@15/bin"))
        assert (binaries / "initdb").is_file(), "PostgreSQL binaries are required for the physical identity gate"
        with socket.socket() as allocation:
            allocation.bind(("127.0.0.1", 0))
            port = allocation.getsockname()[1]
        data = Path(directory) / "data"
        _pg_command(binaries / "initdb", "-D", str(data), "--auth=trust", "--encoding=UTF8", "--no-locale")
        try:
            _pg_command(binaries / "pg_ctl", "-D", str(data), "-l", str(Path(directory) / "server.log"),
                        "-o", f"-F -h 127.0.0.1 -k {directory} -p {port}", "-w", "start")

            def execute(sql):
                return _pg_command(binaries / "psql", "-h", directory, "-p", str(port), "-U", user,
                                   "-d", "postgres", "-v", "ON_ERROR_STOP=1", "-c", sql)

            yield user, port, directory, execute
        finally:
            if (data / "postmaster.pid").is_file():
                _pg_command(binaries / "pg_ctl", "-D", str(data), "-m", "immediate", "-w", "stop")


@pytest.fixture
def isolated_physical_postgresql():
    with _physical_postgresql_cluster() as (user, port, directory, execute):
        execute("CREATE DATABASE physical_target")
        execute("CREATE ROLE physical_reader LOGIN NOSUPERUSER")
        # Installations may grant this function to PUBLIC; test actual denial.
        execute("REVOKE EXECUTE ON FUNCTION pg_catalog.pg_control_system() FROM PUBLIC")
        yield user, port, directory


async def test_postgresql_localhost_and_socket_aliases_are_not_distinct(isolated_physical_postgresql):
    user, port, directory = isolated_physical_postgresql
    urls = [f"postgresql+asyncpg://{user}@{host}:{port}/postgres" for host in ("localhost", "127.0.0.1")]
    urls.append(f"postgresql+asyncpg://{user}@/postgres?host={directory}&port={port}")
    engines = [create_async_engine(url) for url in urls]
    statements = []
    event.listen(engines[0].sync_engine, "before_cursor_execute",
                 lambda _c, _cursor, statement, *_args:statements.append(statement))
    try:
        async with engines[0].connect() as a:
            for engine in engines[1:]:
                async with engine.connect() as b:
                    with pytest.raises(IdentityMigrationError, match="distinct"):
                        await _require_distinct_connections(a, b)
        assert any("system_identifier" in sql and "oid" in sql for sql in statements)
    finally:
        for engine in engines:
            await engine.dispose()


async def test_postgresql_database_oid_distinguishes_same_cluster_databases(isolated_physical_postgresql):
    user, port, _directory = isolated_physical_postgresql
    engines = [create_async_engine(f"postgresql+asyncpg://{user}@127.0.0.1:{port}/{database}")
               for database in ("postgres", "physical_target")]
    try:
        async with engines[0].connect() as a, engines[1].connect() as b:
            await _require_distinct_connections(a, b)
    finally:
        for engine in engines:
            await engine.dispose()


@pytest.mark.parametrize("restricted_side", ["source", "target"])
async def test_postgresql_missing_control_system_permission_fails_closed(
        isolated_physical_postgresql, restricted_side):
    user, port, _directory = isolated_physical_postgresql
    reader = create_async_engine(f"postgresql+asyncpg://physical_reader@127.0.0.1:{port}/postgres")
    target = create_async_engine(f"postgresql+asyncpg://{user}@127.0.0.1:{port}/physical_target")
    try:
        async with reader.connect() as a, target.connect() as b:
            with pytest.raises(IdentityMigrationError, match="physical") as failure:
                if restricted_side == "source":
                    await _require_distinct_connections(a, b)
                else:
                    await _require_distinct_connections(b, a)
            assert "physical_reader" not in str(failure.value)
            assert "pg_control_system" not in str(failure.value)
    finally:
        await reader.dispose()
        await target.dispose()


async def test_postgresql_cluster_identifier_distinguishes_equal_database_oids(
        isolated_physical_postgresql, monkeypatch):
    user, first_port, first_directory = isolated_physical_postgresql
    image = os.environ.get("COMMERCE_TEST_POSTGRES_IMAGE")
    if image:
        original_run = subprocess.run

        def require_cached_docker_second_cluster(command, *args, **kwargs):
            assert Path(command[0]).name != "initdb", "Docker opt-in must not initialize a second native cluster"
            if command[:2] in (["docker", "run"], ["docker", "create"]):
                assert "--pull=never" in command and image in command
                assert command[command.index("--publish") + 1] == "127.0.0.1::5432"
            return original_run(command, *args, **kwargs)

        monkeypatch.setattr(subprocess, "run", require_cached_docker_second_cluster)
    with _physical_postgresql_cluster() as (second_user, port, directory, _execute):
        assert second_user == user and port != first_port
        engines = [create_async_engine(f"postgresql+asyncpg://{user}@/postgres?host={location}&port={number}")
                   for location, number in ((first_directory, first_port), (directory, port))]
        try:
            from MAPstore.identity.migrate import _physical_database_identity, _require_distinct
            _require_distinct(*engines)  # Identical logical DB names/URL hosts are not proof of aliasing.
            async with engines[0].connect() as a, engines[1].connect() as b:
                if image:
                    for db in (a, b):
                        assert 160000 <= int(await db.scalar(text("SHOW server_version_num"))) < 170000
                left, right = await _physical_database_identity(a), await _physical_database_identity(b)
                assert left[1] != right[1] and left[2] == right[2]
                await _require_distinct_connections(a, b)
        finally:
            for engine in engines:
                await engine.dispose()


@pytest.mark.parametrize("aliased_owner", ["source", "identity"])
async def test_seller_postgresql_localhost_alias_blocks_every_mode(
        isolated_physical_postgresql, aliased_owner):
    from MAPstore.backend.domain.seller_models import SellerShop, SellerShopEvent
    from MAPstore.identity.models import Tenant
    from MAPstore.scripts.migrate_seller_shops import migrate_shops, SellerMigrationError
    from sqlalchemy import insert, select
    user, port, _directory = isolated_physical_postgresql
    target = create_async_engine(f"postgresql+asyncpg://{user}@127.0.0.1:{port}/physical_target")
    separate = create_async_engine(f"postgresql+asyncpg://{user}@127.0.0.1:{port}/postgres")
    alias = create_async_engine(f"postgresql+asyncpg://{user}@localhost:{port}/physical_target")
    try:
        for engine in (target, separate):
            async with engine.begin() as db:
                for table in (SellerShop.__table__, SellerShopEvent.__table__, Tenant.__table__):
                    await db.run_sync(table.create)
                await db.execute(insert(Tenant), dict(id="merchant", name="Merchant", slug="merchant",
                    commerce_kind="merchant", plan="free", settings={}))
        source = alias if aliased_owner == "source" else separate
        identity = separate if aliased_owner == "source" else alias
        async with source.begin() as db:
            await db.execute(insert(SellerShop), dict(id="shop-1", tenant_id="merchant",
                store_name="Merchant", store_slug="merchant", status="active", commission_rate_bps=300))
        async with target.connect() as db:
            before = (await db.execute(select(SellerShop.__table__))).mappings().all()
        for mode in ("inspect", "copy", "verify"):
            with pytest.raises(SellerMigrationError, match="distinct"):
                await migrate_shops(source, target, identity,
                    {"version":1, "tenant_kinds":{"merchant":"merchant"}}, mode=mode, dry_run=False)
        async with target.connect() as db:
            assert (await db.execute(select(SellerShop.__table__))).mappings().all() == before
            assert (await db.execute(select(SellerShopEvent.__table__))).all() == []
    finally:
        for engine in (target, separate, alias):
            await engine.dispose()
