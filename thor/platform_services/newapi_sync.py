"""New-API 用量同步：定期拉取网关日志 → 租户月度 token 用量/配额。

策略：每个同步周期从租户 quota_period_end-周期 起点重算（幂等，无需游标），
按令牌名 MAP-TENANT:{tenant_id} 聚合 prompt+completion tokens，写回
billing_accounts.tokens_used；周期过期则滚动到新周期（用量清零）。"""
import asyncio
import logging
import re
import time
from datetime import datetime, timedelta

from sqlalchemy import select

from thor_platform.config import settings
from thor_platform.db import SessionLocal
from thor.domain.models import BillingAccount
from thor.platform_services.newapi import get_client

log = logging.getLogger("newapi-sync")

TENANT_TOKEN_RE = re.compile(r"^MAP-TENANT:([0-9a-fA-F-]+)")
PERIOD_DAYS = 30


def tenant_of_log(item: dict) -> str | None:
    """从日志条目提取租户：优先 token_name，其次解析 username。"""
    name = item.get("token_name") or item.get("tokenName") or ""
    m = TENANT_TOKEN_RE.match(name)
    if m:
        return m.group(1)
    return None


async def sync_once() -> int:
    """一轮同步；返回更新的租户数。"""
    client = get_client()
    if not client.enabled:
        return 0
    now = datetime.utcnow()
    now_ms = int(time.time() * 1000)
    updated = 0
    async with SessionLocal() as db:
        accounts = {a.tenant_id: a for a in (await db.execute(
            select(BillingAccount).where(
                BillingAccount.newapi_token_key != ""))).scalars()}
        if not accounts:
            return 0
        # 各租户周期起点的最小值作为日志拉取下界（重算窗口）
        starts = {}
        for tid, acc in accounts.items():
            end = acc.quota_period_end
            if end is None or end <= now:
                # 新周期：滚动并清零
                acc.quota_period_end = now + timedelta(days=PERIOD_DAYS)
                acc.tokens_used = 0
                end = acc.quota_period_end
                updated += 1
            starts[tid] = end - timedelta(days=PERIOD_DAYS)
        window_start_ms = int(min(starts.values()).timestamp() * 1000)
        logs = await client.list_logs(window_start_ms, now_ms)
        used: dict[str, int] = {}
        for item in logs:
            tid = tenant_of_log(item)
            if not tid or tid not in accounts:
                continue
            ts_ms = item.get("created_at") or item.get("createdAt") or 0
            if ts_ms < int(starts[tid].timestamp() * 1000):
                continue
            used[tid] = used.get(tid, 0) + int(
                (item.get("prompt_tokens") or 0)
                + (item.get("completion_tokens") or 0))
        for tid, total in used.items():
            acc = accounts[tid]
            if acc.tokens_used != total:
                acc.tokens_used = total
                updated += 1
        await db.commit()
    return updated


async def main():
    logging.basicConfig(level=logging.INFO)
    interval = max(60, settings.NEWAPI_SYNC_MINUTES * 60)
    while True:
        try:
            n = await sync_once()
            if n:
                log.info("newapi sync updated %d tenants", n)
        except Exception:
            log.exception("newapi sync tick failed")
        await asyncio.sleep(interval)


if __name__ == "__main__":
    asyncio.run(main())
