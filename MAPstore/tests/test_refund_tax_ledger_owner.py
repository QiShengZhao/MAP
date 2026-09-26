"""Commerce refund ledger must use only an Order-owned read authority."""

import ast
import importlib
import os
from pathlib import Path
import subprocess
import sys

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine


ROOT = Path(__file__).resolve().parents[2]
ORDER_URL = "postgresql+asyncpg://order_runtime:runtime-secret-marker@order.invalid:5432/commerce_order"
LEDGER_URL = "postgresql+asyncpg://ledger_reader:private@order.invalid:5432/commerce_order"


def _ledger():
    return importlib.import_module("MAPstore.scripts.refund_tax_ledger")


def test_ledger_owner_has_no_thor_source_or_import():
    module = _ledger()
    assert not (ROOT / "thor/scripts/refund_tax_ledger.py").exists()
    tree = ast.parse(Path(module.__file__).read_text())
    imports = [node.module or "" for node in ast.walk(tree)
               if isinstance(node, ast.ImportFrom)]
    imports += [alias.name for node in ast.walk(tree)
                if isinstance(node, ast.Import) for alias in node.names]
    assert not any(name == "thor" or name.startswith(("thor.", "thor_platform"))
                   for name in imports)


def test_order_image_carries_commerce_ledger_cli():
    dockerfile = (ROOT / "MAPstore/services/Dockerfile.microservice").read_text()
    assert "MAPstore/scripts/refund_tax_ledger.py /srv/backend/MAPstore/scripts/" in dockerfile


@pytest.mark.parametrize("order,ledger,platform", [
    ("", LEDGER_URL, ""),
    (ORDER_URL, "", ""),
    (ORDER_URL, "not-a-database-url", ""),
    (ORDER_URL, "postgresql+asyncpg://ledger_reader:private@wrong.invalid/commerce_order", ""),
    (ORDER_URL, "postgresql+asyncpg://ledger_reader:private@order.invalid/other", ""),
    (ORDER_URL, ORDER_URL, ""),
    (ORDER_URL, LEDGER_URL, ORDER_URL),
])
def test_ledger_database_url_rejects_wrong_or_shared_authority(
        monkeypatch, order, ledger, platform):
    module = _ledger()
    monkeypatch.setenv("ORDER_DATABASE_URL", order)
    monkeypatch.setenv("COMMERCE_REFUND_LEDGER_DATABASE_URL", ledger)
    monkeypatch.setenv("DATABASE_URL", platform)
    with pytest.raises(module.RefundLedgerError) as error:
        module.ledger_database_url()
    assert "private" not in str(error.value)
    assert "runtime-secret-marker" not in str(error.value)


def test_ledger_database_url_accepts_distinct_reader_for_order(monkeypatch):
    module = _ledger()
    monkeypatch.setenv("ORDER_DATABASE_URL", ORDER_URL)
    monkeypatch.setenv("COMMERCE_REFUND_LEDGER_DATABASE_URL", LEDGER_URL)
    monkeypatch.setenv(
        "DATABASE_URL", "postgresql+asyncpg://platform:secret@platform.invalid/platform")
    assert module.ledger_database_url() == LEDGER_URL


@pytest.mark.asyncio
async def test_ledger_collects_only_recorded_order_facts_in_date_window():
    module = _ledger()
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as db:
            await db.execute(text("""CREATE TABLE orders (
                order_no TEXT, address TEXT, currency TEXT, status TEXT,
                incoterm TEXT, tax_rate_bps INTEGER, refunded_cents INTEGER,
                refunded_tax_cents INTEGER, tax_cents INTEGER, duty_cents INTEGER,
                created_at TEXT)"""))
            await db.execute(text("""INSERT INTO orders VALUES
                ('new', '{"country":"de"}', 'EUR', 'paid', 'DDP', 1900,
                 1000, 160, 200, 20, '2026-09-20 12:00:00'),
                ('historic', '{"country":"fr"}', 'EUR', 'refunded', 'DDP', 2000,
                 500, 0, 100, 0, '2026-09-10 12:00:00'),
                ('too-old', '{}', 'EUR', 'paid', 'DDP', 1000,
                 300, 20, 30, 0, '2026-08-20 12:00:00'),
                ('cancelled', '{}', 'EUR', 'cancelled', 'DDP', 1000,
                 300, 20, 30, 0, '2026-09-20 13:00:00'),
                ('no-refund', '{}', 'EUR', 'paid', 'DDP', 1000,
                 0, 0, 30, 0, '2026-09-20 14:00:00')"""))
        async with engine.connect() as db:
            rows = await module._collect_from_connection(
                db, since="2026-09-01", until="2026-10-01", limit=None)
            limited = await module._collect_from_connection(
                db, since="2026-09-01", until="2026-10-01", limit=1)
    finally:
        await engine.dispose()
    assert [row["order_no"] for row in rows] == ["new", "historic"]
    assert [row["order_no"] for row in limited] == ["new"]
    assert rows[0]["country"] == "DE"
    assert rows[0]["creditable_tax"] == 160
    assert rows[1]["creditable_tax"] == 0
    assert module.missing_tax_record(rows) == [rows[1]]


def test_ledger_refuses_to_sum_mixed_currencies_per_country():
    module = _ledger()
    rows = [
        {"country": "DE", "currency": "EUR", "refunded": 100,
         "creditable_tax": 10, "duty_unrefunded": 0},
        {"country": "DE", "currency": "USD", "refunded": 100,
         "creditable_tax": 10, "duty_unrefunded": 0},
    ]
    with pytest.raises(module.RefundLedgerError, match="mixed currencies"):
        module.summarize(rows)


def test_cli_help_and_invalid_inputs_fail_before_database_connect():
    env = {**os.environ, "PYTHONPATH": str(ROOT),
           "ORDER_DATABASE_URL": ORDER_URL,
           "COMMERCE_REFUND_LEDGER_DATABASE_URL": LEDGER_URL}
    command = [sys.executable, "-m", "MAPstore.scripts.refund_tax_ledger"]
    help_result = subprocess.run(command + ["--help"], cwd=ROOT, env=env,
                                 capture_output=True, text=True, check=False)
    assert help_result.returncode == 0
    assert "--since" in help_result.stdout
    assert "--json" in help_result.stdout
    for argument in (["--since", "bad-date"], ["--until", "2026-02-30"],
                     ["--limit", "0"],
                     ["--since", "2026-09-20", "--until", "2026-09-20"]):
        result = subprocess.run(command + argument, cwd=ROOT, env=env,
                                capture_output=True, text=True, check=False)
        assert result.returncode != 0
        assert "private" not in result.stderr
        assert "runtime-secret-marker" not in result.stderr


def test_cli_missing_reader_fails_without_exposing_order_password():
    env = {**os.environ, "PYTHONPATH": str(ROOT),
           "ORDER_DATABASE_URL": ORDER_URL,
           "COMMERCE_REFUND_LEDGER_DATABASE_URL": ""}
    result = subprocess.run(
        [sys.executable, "-m", "MAPstore.scripts.refund_tax_ledger", "--json"],
        cwd=ROOT, env=env, capture_output=True, text=True, check=False)
    assert result.returncode != 0
    assert "runtime-secret-marker" not in result.stderr
    assert "dedicated Order ledger" in result.stderr


def test_report_refuses_cross_country_mixed_currency_totals(capsys):
    module = _ledger()
    rows = [
        {"country": "DE", "currency": "EUR", "refunded": 100,
         "creditable_tax": 10, "duty_unrefunded": 0},
        {"country": "US", "currency": "USD", "refunded": 100,
         "creditable_tax": 10, "duty_unrefunded": 0},
    ]
    with pytest.raises(module.RefundLedgerError, match="mixed currencies"):
        module._report(rows)
    assert capsys.readouterr().out == ""
