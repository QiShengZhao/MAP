"""Isolated native PostgreSQL fixtures; never reads live DB configuration."""
import os
import subprocess
from pathlib import Path

import pytest
from sqlalchemy.engine import URL


PG_BIN = Path(os.environ.get("APP_TEST_PG_BIN", "/opt/homebrew/opt/postgresql@15/bin"))


@pytest.fixture(scope="module")
def pg_cluster():
    assert (PG_BIN / "initdb").is_file(), "native PostgreSQL binaries are required; set APP_TEST_PG_BIN"
    directory = Path(subprocess.check_output(["mktemp", "-d", "/private/tmp/db-adoption.XXXXXX"], text=True).strip())
    initialized = subprocess.run([str(PG_BIN / "initdb"), "-D", str(directory / "data"),
                    "-U", "adoption_fixture_admin", "-A", "trust", "--no-locale"],
                   capture_output=True)
    assert initialized.returncode == 0, initialized.stderr.decode()
    subprocess.run([str(PG_BIN / "pg_ctl"), "-D", str(directory / "data"),
                    "-l", str(directory / "postgres.log"), "-o",
                    f"-h '' -p 55443 -k {directory} -c max_locks_per_transaction=512",
                    "-w", "start"], check=True, capture_output=True)
    try:
        yield directory
    finally:
        subprocess.run([str(PG_BIN / "pg_ctl"), "-D", str(directory / "data"),
                        "-m", "immediate", "-w", "stop"], check=True, capture_output=True)
        # Keep the dump, logs and receipts for review; no broad cleanup.


def database(directory, name):
    subprocess.run([str(PG_BIN / "createdb"), "-h", str(directory), "-p", "55443",
                    "-U", "adoption_fixture_admin", name], check=True, capture_output=True)
    return URL.create("postgresql+psycopg2", username="adoption_fixture_admin",
                      database=name, query={"host": str(directory), "port": "55443"}).render_as_string()
