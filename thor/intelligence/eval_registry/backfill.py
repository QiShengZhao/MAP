"""把存量 ``eval_cases`` 行迁入 ``eval_registry_cases`` 的幂等回填
（三期批次 3B0-2，docs/phase3/batch3B-plan.md §2）。

与 ``capture.py`` 的分工：``capture.capture_rejection_case`` 处理 3B0-2
上线**之后**的新驳回（双写，实时）；本模块处理 3B0-2 上线**之前**已经
写进 ``eval_cases`` 的历史行（批量，一次性回填）。两者共用同一套
``case_key`` 派生公式（``capture.rejection_case_key``），所以同一次真实
驳回事件不论走哪条路径迁入 ``eval_registry_cases``，落地的都是同一行
——旧表里那些「3B0-2 上线前就存在、上线后又被双写路径按 decision_id
重新算出同一个 case_key」的历史行，回填不会与双写产生的行打架、也不会
长出重复行。

执行载体：本函数是纯逻辑（接收一个同步 DBAPI 连接/Connection，不关心
调用方是 alembic 迁移还是脚本），被
``backend/alembic/versions/20260817_0137_eval_cases_backfill.py`` 的
``upgrade()`` 调用，同时也被 ``integration/legacy/backend_tests/test_eval_cases_migration.py``
直接调用做单测——不写两份逻辑（同 ``20260813_0084_shipment_items.py`` /
``test_shipment_items.py`` 的先例）。选 alembic 数据迁移而不是独立脚本
（对照 ``backend/scripts/split_databases.py`` 的先例）的理由见迁移文件
docstring。
"""
from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import insert, select
from sqlalchemy.engine import Connection

from thor.intelligence.eval_registry.capture import (DATASET_KEY, SOURCE,
                                                     rejection_case_key)


def backfill_eval_registry_cases(bind: Connection) -> int:
    """把 ``eval_cases`` 的每一行映射成一行 ``eval_registry_cases``，返回
    本次实际新插入的行数。

    幂等 / 断点续跑安全：不是「整批开一个事务,失败就全部重来」，而是逐行
    按 ``(tenant_id, case_key)`` 是否已存在于 ``eval_registry_cases`` 判断
    要不要插入——这意味着：

    - 重复整体调用（比如迁移被重跑）：所有旧行推出的 case_key 都已存在，
      本次新插入 0 行。
    - 前 k 行已经迁完时中断（比如批量执行中途失败）、之后重跑全量：前 k
      行对应的 case_key 已在 ``existing_keys`` 里，被跳过；只补插剩下的
      行。不需要额外的「迁移进度」记录表，「新表里已经有没有这一行」
      本身就是进度状态。
    - 3B0-2 上线后，同一条历史驳回如果恰好也被 ``capture.
      capture_rejection_case`` 双写过（case_key 用同一条公式推出,完全
      相同），这里同样会命中 existing_keys 而跳过，不会插出重复行。

    ``input_snapshot`` 在旧行原始快照基础上补四个溯源键
    （``legacy_decision_id``/``legacy_rejected_reason``/
    ``legacy_eval_case_id``/``legacy_env``）——旧表的 ``decision_id``/
    ``rejected_reason``/``id``/``env`` 四列在新表没有对应列（同
    ``capture.capture_rejection_case`` 的理由：不是 Dataset/Case 生命周期
    本身要求的字段，折进不透明快照）。``legacy_eval_case_id`` 单独存旧行
    自身 id——即使 ``decision_id`` 缺失导致多条历史行共享同一个
    fallback case_key（见 ``capture.rejection_case_key`` 的兜底分支），
    这个键仍然能一眼查出这行新记录具体来自旧表哪一行。
    """
    from thor.domain.eval_models import EvalRegistryCase
    from thor.domain.models import EvalCaseRecord

    old_table = EvalCaseRecord.__table__
    new_table = EvalRegistryCase.__table__

    old_rows = bind.execute(select(old_table)).mappings().all()
    if not old_rows:
        return 0

    existing_keys = {
        (tid, ck) for tid, ck in bind.execute(
            select(new_table.c.tenant_id, new_table.c.case_key))
    }

    to_insert: list[dict[str, Any]] = []
    for row in old_rows:
        case_key = rejection_case_key(row["decision_id"], row["id"])
        key = (row["tenant_id"], case_key)
        if key in existing_keys:
            continue

        snapshot = dict(row["input_snapshot"] or {})
        snapshot["legacy_decision_id"] = row["decision_id"]
        snapshot["legacy_rejected_reason"] = row["rejected_reason"]
        snapshot["legacy_eval_case_id"] = row["id"]
        snapshot["legacy_env"] = row["env"]

        to_insert.append(dict(
            id=str(uuid.uuid4()), tenant_id=row["tenant_id"],
            case_key=case_key, version=1, dataset_key=DATASET_KEY,
            source=SOURCE, domain=row["domain"] or "",
            tags=list(row["tags"] or []), input_snapshot=snapshot,
            assertions=[], scoring_fn="", n_repeats=3, status="active",
            created_at=row["created_at"]))
        existing_keys.add(key)

    if to_insert:
        bind.execute(insert(new_table), to_insert)
    return len(to_insert)
