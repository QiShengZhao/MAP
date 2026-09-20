"""Persist the in-code DomainPack playbooks to the ``playbooks`` authority table.

Playbook 契约对象由 commerce pack 在 Python 里构造
（``cart_recovery.build_playbook`` / ``pricing.build_playbook``），挂在 DomainPack
上。此前 ``register_pack`` 只保留工具与信号、丢弃 Playbook，且无人持久化——
重启即丢，没有可查询的 Authority 行。本脚本是补齐该写入路径的运维级、
租户级、幂等播种器：装配统一注册表（现在保留 Playbook），用
``guard_models._playbook_to_json`` 序列化每个 Playbook，经
``version_models.write_playbook_version`` 落库——后者对
``(playbook_id, version)`` 幂等、拒绝静默内容覆盖。

在 Compose 网络或配置好 DATABASE_URL 的可信主机上运行：

    DATABASE_URL=... python -m thor.scripts.seed_playbooks --tenant-id <tid>

重跑对内容未变的 Playbook 是 no-op；版本号提升产生新行；复用已存在版本号
但内容不同会被拒绝（raise），绝不静默覆盖。Commerce pack 缺席时
（Thor-only 部署）注册表无 Playbook，脚本如实报告 0 条并正常退出。
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from sqlalchemy import select  # noqa: E402

from thor.domain.guard_models import _playbook_to_json  # noqa: E402
from thor.domain.version_models import (  # noqa: E402
    PlaybookVersion, write_playbook_version)
from thor.engine.contracts import Playbook  # noqa: E402,F401  typing/契约
from thor.packs.assembly import build_unified_registry  # noqa: E402
from thor_platform.db import tenant_session  # noqa: E402


async def seed(tenant_id: str, created_by: str) -> dict:
    """持久化注册表中全部 Playbook。返回 {persisted, skipped, total} 摘要。"""
    registry = build_unified_registry()
    playbooks = registry.playbooks()
    summary = {"total": len(playbooks), "persisted": 0, "skipped": 0}
    if not playbooks:
        # Thor-only 部署无 commerce pack → 注册表无 Playbook，如实返回。
        return summary
    async with tenant_session(tenant_id) as db:
        for pb in playbooks:
            definition = _playbook_to_json(pb)
            before = (await db.execute(select(PlaybookVersion).where(
                PlaybookVersion.entity_id == pb.id,
                PlaybookVersion.version == pb.version,
            ))).scalar_one_or_none()
            if before is not None and before.content_snapshot == definition:
                summary["skipped"] += 1
                continue
            await write_playbook_version(
                db, tenant_id=tenant_id, playbook_id=pb.id,
                version=pb.version, definition=definition,
                created_by=created_by,
                change_reason="seed_playbooks authority bootstrap")
            summary["persisted"] += 1
        await db.commit()
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Persist in-code DomainPack playbooks to the playbooks table")
    parser.add_argument("--tenant-id", required=True,
                        help="RLS 租户上下文（playbooks 表的 tenant_id）")
    parser.add_argument("--created-by", default="seed_playbooks",
                        help="写入审计的 created_by（默认 seed_playbooks）")
    args = parser.parse_args()
    summary = asyncio.run(seed(args.tenant_id, args.created_by))
    print(f"playbooks seed: tenant={args.tenant_id} "
          f"total={summary['total']} persisted={summary['persisted']} "
          f"skipped={summary['skipped']}")


if __name__ == "__main__":
    main()
