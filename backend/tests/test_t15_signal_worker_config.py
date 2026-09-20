import asyncio

import pytest

from thor_platform.observability.t15_signal_worker import _main, _parser


def test_worker_database_url_cli_argument_overrides_erp_environment(monkeypatch):
    monkeypatch.setenv("ERP_DATABASE_URL", "postgresql+asyncpg://erp-env/db")
    args = _parser().parse_args(["--database-url", "postgresql+asyncpg://cli/db"])

    assert args.database_url == "postgresql+asyncpg://cli/db"


def test_worker_uses_only_erp_database_url_and_ignores_generic_fallback(monkeypatch):
    monkeypatch.delenv("ERP_DATABASE_URL", raising=False)
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://wrong-owner/db")

    args = _parser().parse_args([])

    assert args.database_url == ""


def test_worker_prefers_erp_database_url_when_cli_argument_is_absent(monkeypatch):
    monkeypatch.setenv("ERP_DATABASE_URL", "postgresql+asyncpg://erp-owner/db")
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://wrong-owner/db")

    args = _parser().parse_args([])

    assert args.database_url == "postgresql+asyncpg://erp-owner/db"


def test_worker_missing_database_url_fails_closed_with_nonzero_exit(monkeypatch):
    monkeypatch.delenv("ERP_DATABASE_URL", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    args = _parser().parse_args(["--once"])

    with pytest.raises(SystemExit) as exc_info:
        asyncio.run(_main(args))

    assert exc_info.value.code != 0
