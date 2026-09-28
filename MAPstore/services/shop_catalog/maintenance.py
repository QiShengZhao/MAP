"""Catalog-owned low-stock patrol; static FX prices are not auto-scheduled."""
from __future__ import annotations

import asyncio
import logging
import re

from MAPstore.backend.platform_services.shop_automation import (
    KIND_LOW_STOCK, run_kinds,
)
from MAPstore.core.config import settings
from MAPstore.core.database import session_for
from MAPstore.core.db_bindings import CATALOG
from MAPstore.core.maintenance import run_owned_maintenance


log = logging.getLogger("shop_catalog.maintenance")
_TENANT_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,35}$")


async def low_stock_tick():
    tenant_id = settings.COMMERCE_PLATFORM_TENANT_ID.strip()
    if not _TENANT_ID.fullmatch(tenant_id):
        raise RuntimeError("Commerce platform tenant is not configured")

    async def work():
        async with session_for(CATALOG) as db:
            runs = await run_kinds(db, tenant_id, [KIND_LOW_STOCK])
            if len(runs) != 1 or runs[0].status != "completed":
                raise RuntimeError("Catalog low-stock automation failed")
            return runs

    return await run_owned_maintenance(
        "catalog.low_stock", work, interval_seconds=1800,
        lease_seconds=900)


async def low_stock_loop() -> None:
    while True:
        try:
            await low_stock_tick()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Catalog low-stock tick failed")
        await asyncio.sleep(60)
