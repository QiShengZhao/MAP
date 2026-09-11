"""三期批次 3B0-2：``eval_cases`` 旧表迁入 EvalRegistry（双写 + 存量回填）。

覆盖任务交付的四条 Tests First 要求
（docs/phase3/batch3B-plan.md §2 · TASK 3B0-2）：

1. 双写：``capture_rejection_case`` 调一次,旧表 1 行 + 新表 1 行,旧表行
   与旧实现（``MAPstore/services/shop_erp/api.py:_capture_rejection_eval_case``）
   产出字段级等价。
2. 回填幂等：造 N 行旧数据 → 回填 → 新表 N 行；再跑一遍仍 N 行。
3. 回填字段映射正确：input_snapshot / assertions / domain / tags 各有
   断言。
4. 部分迁移中断重跑安全：前 k 行已迁的状态下重跑全量。

另外覆盖一条双写与回填的交叉一致性：两条路径共享同一套 case_key 派生
公式,交叉重跑不产生重复行（3B0-2 「双写并行不立即封口」这条迁移纪律
能安全落地的前提）。

不覆盖 Eval Harness 打分/gate 判定本身（那是 test_eval_registry.py 与
test_engine_eval.py 的事）；这里只守持久层的数据搬运是不是对的。
"""
import importlib.util
from pathlib import Path

import pytest
from sqlalchemy import func, select

from thor.domain.eval_models import EvalRegistryCase
from thor.domain.models import EvalCaseRecord
from thor.intelligence.eval_registry.backfill import backfill_eval_registry_cases
from thor.intelligence.eval_registry.capture import (capture_rejection_case,
                                                     rejection_case_key)

pytestmark = pytest.mark.asyncio

TENANT = "tenant-eval-migration"

_MIGRATION = (Path(__file__).resolve().parents[1] / "alembic" / "versions"
              / "20260817_0137_eval_cases_backfill.py")


def _load_migration():
    spec = importlib.util.spec_from_file_location("mig0137", _MIGRATION)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _snapshot(tag="a"):
    """与 MAPstore/services/shop_erp/api.py:reject_agent_run 组装的快照同形状
    （signals/memory_hits/objective/available_tools/playbook/clock/
    legacy_erp_context 六键 + 一个 legacy 键），不是随手编的字典。"""
    return {
        "signals": {}, "memory_hits": [], "objective": {},
        "available_tools": [], "playbook": {"id": f"legacy:erp-{tag}",
                                            "version": 0},
        "clock": "2026-08-17T00:00:00",
        "legacy_erp_context": {"input": {"tag": tag}, "plan": {},
                               "output": {}},
    }


async def _insert_legacy_row(db_session, decision_id: str, reason: str,
                             tenant_id: str = TENANT) -> EvalCaseRecord:
    """模拟 3B0-2 上线前就已经写进 eval_cases 的历史行（走旧实现的构造
    方式,不经过 capture_rejection_case）。"""
    row = EvalCaseRecord(
        tenant_id=tenant_id, domain="commerce", tags=["rejected"],
        decision_id=decision_id, rejected_reason=reason,
        input_snapshot=_snapshot(decision_id))
    db_session.add(row)
    await db_session.flush()
    return row


async def _run_backfill(db_session) -> int:
    conn = await db_session.connection()
    n = await conn.run_sync(
        lambda sync_conn: backfill_eval_registry_cases(sync_conn))
    await db_session.commit()
    return n


# ================================================================ 1. 双写

async def test_dual_write_produces_field_equivalent_legacy_row(db_session):
    """新实现写进旧表的那一行,必须与旧实现产出的字段完全一致——这是
    「双写并行」这条迁移纪律要求的可对比性前提,不是碰巧通过。"""
    snapshot = _snapshot("dual")
    legacy, registry = await capture_rejection_case(
        db_session, tenant_id=TENANT, decision_id="dec-1",
        reason="毛利算错了", snapshot=snapshot)
    await db_session.commit()

    # 字段级参照：照抄旧实现 MAPstore/services/shop_erp/api.py:868-871 的构造。
    reference = EvalCaseRecord(
        tenant_id=TENANT, domain="commerce", tags=["rejected"],
        decision_id="dec-1", rejected_reason="毛利算错了",
        input_snapshot=snapshot)

    assert legacy.tenant_id == reference.tenant_id
    assert legacy.domain == reference.domain
    assert legacy.tags == reference.tags
    assert legacy.decision_id == reference.decision_id
    assert legacy.rejected_reason == reference.rejected_reason
    assert legacy.input_snapshot == reference.input_snapshot
    assert legacy.env == "prod", "旧实现从未显式设置 env,应保持列默认值"

    old_count = await db_session.scalar(
        select(func.count()).select_from(EvalCaseRecord).where(
            EvalCaseRecord.tenant_id == TENANT))
    assert old_count == 1, "双写不该多写/漏写旧表行"

    assert registry.case_key == rejection_case_key("dec-1")
    assert registry.version == 1
    assert registry.source == "production"
    assert registry.dataset_key == "rejection_capture"
    assert registry.domain == "commerce"
    assert registry.tags == ["rejected"]
    assert registry.input_snapshot["legacy_decision_id"] == "dec-1"
    assert registry.input_snapshot["legacy_rejected_reason"] == "毛利算错了"
    # 原始快照内容原样保留,不是被溯源键覆盖掉
    assert registry.input_snapshot["clock"] == snapshot["clock"]
    assert registry.input_snapshot["legacy_erp_context"] == \
        snapshot["legacy_erp_context"]


async def test_dual_write_is_idempotent_on_registry_side(db_session):
    """同一 decision_id 被调用两次（防御性场景,如上层重试）：新表不长出
    第二行,幂等更新反映最新一次调用。"""
    await capture_rejection_case(
        db_session, tenant_id=TENANT, decision_id="dec-retry",
        reason="第一次", snapshot=_snapshot("r1"))
    await capture_rejection_case(
        db_session, tenant_id=TENANT, decision_id="dec-retry",
        reason="第二次", snapshot=_snapshot("r2"))
    await db_session.commit()

    registry_count = await db_session.scalar(
        select(func.count()).select_from(EvalRegistryCase).where(
            EvalRegistryCase.tenant_id == TENANT,
            EvalRegistryCase.case_key == rejection_case_key("dec-retry")))
    assert registry_count == 1

    row = await db_session.scalar(select(EvalRegistryCase).where(
        EvalRegistryCase.tenant_id == TENANT,
        EvalRegistryCase.case_key == rejection_case_key("dec-retry")))
    assert row.input_snapshot["legacy_rejected_reason"] == "第二次"


# ============================================================== 2/3. 回填

async def test_backfill_is_idempotent(db_session):
    for i in range(5):
        await _insert_legacy_row(db_session, f"dec-bf-{i}", f"reason-{i}")
    await db_session.commit()

    first = await _run_backfill(db_session)
    assert first == 5
    count = await db_session.scalar(
        select(func.count()).select_from(EvalRegistryCase).where(
            EvalRegistryCase.tenant_id == TENANT,
            EvalRegistryCase.dataset_key == "rejection_capture"))
    assert count == 5

    second = await _run_backfill(db_session)
    assert second == 0, "重跑不该再插入"
    count_again = await db_session.scalar(
        select(func.count()).select_from(EvalRegistryCase).where(
            EvalRegistryCase.tenant_id == TENANT,
            EvalRegistryCase.dataset_key == "rejection_capture"))
    assert count_again == 5


async def test_backfill_field_mapping(db_session):
    row = await _insert_legacy_row(db_session, "dec-map", "库存不够")
    await db_session.commit()
    await _run_backfill(db_session)

    case = await db_session.scalar(select(EvalRegistryCase).where(
        EvalRegistryCase.tenant_id == TENANT,
        EvalRegistryCase.case_key == rejection_case_key("dec-map")))
    assert case is not None
    assert case.domain == "commerce"
    assert case.tags == ["rejected"]
    assert case.source == "production"
    assert case.dataset_key == "rejection_capture"
    assert case.version == 1
    assert case.assertions == []
    assert case.input_snapshot["legacy_decision_id"] == "dec-map"
    assert case.input_snapshot["legacy_rejected_reason"] == "库存不够"
    assert case.input_snapshot["legacy_eval_case_id"] == row.id
    assert case.input_snapshot["legacy_env"] == "prod"
    # 原始快照的六个契约键必须原样搬过来,不是只留溯源键
    for key in ("signals", "memory_hits", "objective", "available_tools",
                "playbook", "clock", "legacy_erp_context"):
        assert key in case.input_snapshot, f"回填丢了快照键 {key}"


async def test_backfill_falls_back_to_row_id_when_decision_id_is_empty(
        db_session):
    """防御性分支：历史脏数据里 decision_id 可能是空字符串（列默认值）,
    这时用旧行自身 id 兜底派生 case_key,不同的空 decision_id 行不会
    互相覆盖。"""
    row = EvalCaseRecord(
        tenant_id=TENANT, domain="commerce", tags=["rejected"],
        decision_id="", rejected_reason="没有关联决策",
        input_snapshot=_snapshot("no-decision"))
    db_session.add(row)
    await db_session.flush()
    await db_session.commit()

    await _run_backfill(db_session)

    case = await db_session.scalar(select(EvalRegistryCase).where(
        EvalRegistryCase.tenant_id == TENANT,
        EvalRegistryCase.case_key == rejection_case_key("", row.id)))
    assert case is not None
    assert case.input_snapshot["legacy_eval_case_id"] == row.id


# ================================================== 4. 部分迁移中断重跑

async def test_backfill_partial_migration_then_full_rerun_is_safe(
        db_session):
    """前 k 行已经迁完的状态下重跑全量,不产生重复行,也不漏剩下的行。"""
    for i in range(3):
        await _insert_legacy_row(db_session, f"dec-partial-{i}", "reason")
    await db_session.commit()
    first = await _run_backfill(db_session)
    assert first == 3, "第一批 3 行应该全部迁入"

    for i in range(3, 7):
        await _insert_legacy_row(db_session, f"dec-partial-{i}", "reason")
    await db_session.commit()
    second = await _run_backfill(db_session)
    assert second == 4, "只应该补插新出现的 4 行,不重复迁前 3 行"

    total = await db_session.scalar(
        select(func.count()).select_from(EvalRegistryCase).where(
            EvalRegistryCase.tenant_id == TENANT,
            EvalRegistryCase.dataset_key == "rejection_capture"))
    assert total == 7


# ==================================================== 双写 × 回填 一致性

async def test_backfill_reconciles_with_dual_write_without_duplicating(
        db_session):
    """3B0-2 上线后写入的驳回,经双写路径已经同时存在于旧表和新表。之后
    如果对全量 eval_cases 重新跑一次回填（比如运维误操作/补跑）,不应该
    给这条已经进过 eval_registry_cases 的记录再插出第二行——两条路径
    共享同一套 case_key 派生公式就是为了保这个,这是「双写并行不立即
    封口」这条纪律能安全落地的前提。"""
    await capture_rejection_case(
        db_session, tenant_id=TENANT, decision_id="dec-live",
        reason="双写路径产生", snapshot=_snapshot("live"))
    await db_session.commit()

    n = await _run_backfill(db_session)
    assert n == 0, "双写已经写过的 case_key 不该被回填重复插入"

    count = await db_session.scalar(
        select(func.count()).select_from(EvalRegistryCase).where(
            EvalRegistryCase.tenant_id == TENANT,
            EvalRegistryCase.case_key == rejection_case_key("dec-live")))
    assert count == 1


# ============================================================ 迁移文件本身

def test_migration_declares_correct_chain_position():
    """迁移号按 docs/phase3/parallel-plan.md §4 自由池首号占用：0137。
    down_revision=0116：初版挂 0117 与并行 A 会话的 0111（同挂 0117）分叉
    成双头，按「后落地者重挂」惯例改挂 A 链顶 0116——链条
    0110→0117→0111→0116→0137 单头（详见迁移文件头「链条校准」注释）。
    """
    mod = _load_migration()
    assert mod.revision == "0137"
    assert mod.down_revision == "0116"


def test_migration_downgrade_is_honest_noop():
    """downgrade 不提供假装安全的删除——回填行与双写行共用 case_key
    命名空间,迁移完成后无法安全区分,诚实的选择是 no-op（模块 docstring
    有说明理由）。这里只断言它确实是空操作、不抛异常、不需要 op 上下文
    也能调用。"""
    mod = _load_migration()
    mod.downgrade()  # 不依赖 op.get_bind(),不应该抛
