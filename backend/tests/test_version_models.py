"""3A0-4 版本表：AgentDef/WorkflowDef/Skill 自动落版本 + playbooks 写入服务。

对应 ``docs/phase3/batch3A-plan.md`` §2.3 TASK 3A0-4 的 Tests First 清单：
更新自动 +1 版本 / 内容未变不加版本 / 并发（连续）更新版本连续 /
回填 v1 幂等 / RLS 隔离 / ``(entity_id, version)`` 唯一约束。
"""
import importlib.util
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker

from thor.domain import version_models  # noqa: F401  激活 before_flush 监听器
from thor.domain.models import AgentDef, Base, Skill, WorkflowDef
from thor.domain.version_models import (AgentVersion, PlaybookVersion,
                                       SkillVersion, WorkflowVersion,
                                       write_playbook_version)

pytestmark = pytest.mark.asyncio


@pytest.fixture
async def session(db_engine):
    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    async with factory() as s:
        yield s


async def _mk_agent(session, **overrides) -> AgentDef:
    a = AgentDef(tenant_id=overrides.pop("tenant_id", "t1"),
                name=overrides.pop("name", "agent-1"),
                instructions=overrides.pop("instructions", "v1 instructions"),
                **overrides)
    session.add(a)
    await session.commit()
    return a


# ---------- 更新自动 +1 版本 ----------

async def test_update_creates_version_row_with_pre_change_content(session):
    a = await _mk_agent(session)
    a.instructions = "v2 instructions"
    await session.commit()

    rows = (await session.execute(select(AgentVersion).where(
        AgentVersion.entity_id == a.id))).scalars().all()
    assert len(rows) == 1
    assert rows[0].version == 1
    assert rows[0].tenant_id == "t1"
    # 版本行存的是「即将被覆盖的旧内容」，不是新内容——新内容只在主表
    # 当前行里，不在版本表里重复一份。
    assert rows[0].content_snapshot["instructions"] == "v1 instructions"
    assert a.instructions == "v2 instructions"


async def test_workflow_and_skill_are_also_auto_versioned(session):
    wf = WorkflowDef(tenant_id="t1", name="wf-1", nodes=[], edges=[])
    session.add(wf)
    await session.commit()
    wf.nodes = [{"id": "n1", "type": "agent"}]
    await session.commit()

    wf_versions = (await session.execute(select(WorkflowVersion).where(
        WorkflowVersion.entity_id == wf.id))).scalars().all()
    assert len(wf_versions) == 1
    assert wf_versions[0].version == 1
    assert wf_versions[0].content_snapshot["nodes"] == []

    sk = Skill(tenant_id="t1", name="sk-1", instructions="do x")
    session.add(sk)
    await session.commit()
    sk.instructions = "do y"
    await session.commit()

    sk_versions = (await session.execute(select(SkillVersion).where(
        SkillVersion.entity_id == sk.id))).scalars().all()
    assert len(sk_versions) == 1
    assert sk_versions[0].content_snapshot["instructions"] == "do x"


async def test_no_bypass_regardless_of_which_field_changes(session):
    """监听器挂在 Session 级 before_flush，不区分调用是谁发起的——直接
    ORM 赋值 + commit（不经过任何 service 函数）也必须落版本行，这正是
    「无旁路」要证明的事：不存在能绕开它的写路径。"""
    a = await _mk_agent(session)
    a.enabled = False
    await session.commit()
    rows = (await session.execute(select(AgentVersion).where(
        AgentVersion.entity_id == a.id))).scalars().all()
    assert len(rows) == 1
    assert rows[0].content_snapshot["enabled"] is True


# ---------- 内容未变不加版本 ----------

async def test_reassigning_same_value_does_not_create_version(session):
    a = await _mk_agent(session)
    a.instructions = a.instructions
    a.enabled = a.enabled
    a.tools = list(a.tools)
    await session.commit()

    rows = (await session.execute(select(AgentVersion).where(
        AgentVersion.entity_id == a.id))).scalars().all()
    assert rows == []


async def test_unrelated_row_touch_does_not_create_version(session):
    """只在 session 里 add 一个别的对象、不碰 AgentDef，不该给它记版本。"""
    a = await _mk_agent(session)
    session.add(AgentDef(tenant_id="t1", name="agent-2", instructions="x"))
    await session.commit()
    rows = (await session.execute(select(AgentVersion).where(
        AgentVersion.entity_id == a.id))).scalars().all()
    assert rows == []


# ---------- 并发（连续）更新版本连续 ----------

async def test_sequential_updates_get_consecutive_versions(session):
    a = await _mk_agent(session)
    for i in range(2, 6):
        a.instructions = f"instructions v{i}"
        await session.commit()

    rows = (await session.execute(select(AgentVersion).where(
        AgentVersion.entity_id == a.id).order_by(
        AgentVersion.version))).scalars().all()
    assert [r.version for r in rows] == [1, 2, 3, 4]
    assert [r.content_snapshot["instructions"] for r in rows] == [
        "v1 instructions", "instructions v2", "instructions v3",
        "instructions v4"]


async def test_duplicate_entity_version_pair_rejected_by_unique_constraint(
        session):
    """(entity_id, version) 唯一约束——这是真正并发写入（两个事务同时算出
    同一个 next_version）时的安全网：后提交的一方在这里被数据库拒绝，
    而不是静默产生重复版本号。这里直接手工造出这个冲突来验证约束本身
    生效，不依赖能否真的用 sqlite 模拟出竞态时序。"""
    a = await _mk_agent(session)
    session.add(AgentVersion(tenant_id="t1", entity_id=a.id, version=1,
                             content_snapshot={"instructions": "x"}))
    await session.commit()

    session.add(AgentVersion(tenant_id="t1", entity_id=a.id, version=1,
                             content_snapshot={"instructions": "y"}))
    with pytest.raises(IntegrityError):
        await session.commit()


# ---------- RLS 隔离 ----------

async def test_version_rows_are_scoped_per_tenant(session):
    a1 = await _mk_agent(session, tenant_id="t1", name="agent-t1")
    a2 = await _mk_agent(session, tenant_id="t2", name="agent-t2")
    a1.instructions = "changed for t1"
    a2.instructions = "changed for t2"
    await session.commit()

    t1_rows = (await session.execute(select(AgentVersion).where(
        AgentVersion.tenant_id == "t1"))).scalars().all()
    t2_rows = (await session.execute(select(AgentVersion).where(
        AgentVersion.tenant_id == "t2"))).scalars().all()
    assert {r.entity_id for r in t1_rows} == {a1.id}
    assert {r.entity_id for r in t2_rows} == {a2.id}


def test_all_four_tables_carry_tenant_id_for_rls_auto_enrollment():
    """``app.infra.db.RLS_SQL`` 对「全部带 tenant_id 列的基表」动态扫描
    并启用 RLS——四张新表不需要额外代码接入，只要这一列存在即可。真正
    的 Postgres RLS 强制生效（FORCE ROW LEVEL SECURITY + policy）由
    ``test_db_security.py`` 做结构性断言、由迁移在 postgres 方言下执行
    ``RLS_SQL`` 落地；这里只保证前提条件成立。"""
    for table in (AgentVersion, WorkflowVersion, SkillVersion,
                  PlaybookVersion):
        assert "tenant_id" in table.__table__.columns


# ---------- (entity_id, version) 唯一约束（结构性） ----------

def test_unique_constraint_declared_on_all_four_tables():
    for table in (AgentVersion, WorkflowVersion, SkillVersion,
                  PlaybookVersion):
        uniques = [c for c in table.__table__.constraints
                  if getattr(c, "columns", None) is not None
                  and {col.name for col in c.columns} == {"entity_id",
                                                           "version"}]
        assert uniques, f"{table.__tablename__} 缺 (entity_id, version) 唯一约束"


# ---------- playbooks 写入服务 ----------

async def test_playbook_write_service_persists_and_is_idempotent(session):
    definition = {"id": "commerce.reprice", "version": 1,
                 "domain": "commerce"}
    row1 = await write_playbook_version(
        session, tenant_id="t1", playbook_id="commerce.reprice", version=1,
        definition=definition)
    await session.commit()
    assert row1.version == 1
    assert row1.playbook_id == "commerce.reprice"
    assert row1.entity_id == "commerce.reprice"

    row2 = await write_playbook_version(
        session, tenant_id="t1", playbook_id="commerce.reprice", version=1,
        definition=definition)
    await session.commit()
    assert row2.id == row1.id

    rows = (await session.execute(select(PlaybookVersion).where(
        PlaybookVersion.playbook_id == "commerce.reprice"))).scalars().all()
    assert len(rows) == 1


async def test_playbook_write_service_rejects_silent_overwrite(session):
    await write_playbook_version(
        session, tenant_id="t1", playbook_id="commerce.reprice", version=1,
        definition={"a": 1})
    await session.commit()

    with pytest.raises(ValueError):
        await write_playbook_version(
            session, tenant_id="t1", playbook_id="commerce.reprice",
            version=1, definition={"a": 2})


async def test_playbook_new_version_is_a_separate_row(session):
    await write_playbook_version(
        session, tenant_id="t1", playbook_id="commerce.reprice", version=1,
        definition={"a": 1})
    await session.commit()
    await write_playbook_version(
        session, tenant_id="t1", playbook_id="commerce.reprice", version=2,
        definition={"a": 2})
    await session.commit()

    rows = (await session.execute(select(PlaybookVersion).where(
        PlaybookVersion.playbook_id == "commerce.reprice").order_by(
        PlaybookVersion.version))).scalars().all()
    assert [r.version for r in rows] == [1, 2]
    assert [r.content_snapshot["a"] for r in rows] == [1, 2]


# ---------- 审计元数据（session.info → 版本行 created_by / change_reason） ----------

async def test_version_metadata_flows_from_session_info_to_row(session):
    """路由层在 commit 前设 ``session.info["version_created_by"/
    "version_change_reason"]``；before_flush 钩子读它填进版本行。不设则两列
    为空——这是 Agent/Workflow/Skill 版本表审计元数据的真正写入路径，
    路由（routes_agent/routes_workflow/routes_skill/platform disable/enable）
    依赖的就是这条机制。"""
    a = await _mk_agent(session)
    session.info["version_created_by"] = "user-123"
    session.info["version_change_reason"] = "tighten refund policy"
    a.instructions = "v2 with metadata"
    await session.commit()

    rows = (await session.execute(select(AgentVersion).where(
        AgentVersion.entity_id == a.id))).scalars().all()
    assert len(rows) == 1
    assert rows[0].created_by == "user-123"
    assert rows[0].change_reason == "tighten refund policy"


async def test_version_metadata_absent_when_session_info_unset(session):
    """不设 session.info 时两列保持空串，版本行仍正常写入（快照不丢）。"""
    a = await _mk_agent(session)
    a.instructions = "v2 no metadata"
    await session.commit()

    rows = (await session.execute(select(AgentVersion).where(
        AgentVersion.entity_id == a.id))).scalars().all()
    assert len(rows) == 1
    assert rows[0].created_by == ""
    assert rows[0].change_reason == ""


# ---------- register_pack 保留 Playbook ----------

def test_register_pack_retains_playbooks_for_authority_seeding():
    """register_pack 此前只保留 tools/signals、丢弃 Playbook；保留后
    playbooks() 取出可被 seed_playbooks 脚本持久化到 playbooks 版本表。

    用轻量 namespace 绕开 DomainPack.__post_init__ 的跨引用校验（signal/tool
    必须先声明）——那条契约不是本测试对象；本测试只验「注册阶段是否保留
    Playbook」。Playbook 本身走 ``playbook_from_dict`` 真实构造（域名命名空间
    校验仍生效）。
    """
    from types import SimpleNamespace

    from thor.engine.playbook import playbook_from_dict
    from thor.engine.registry import ToolRegistry

    pb = playbook_from_dict({
        "id": "test-domain.reprice", "version": 1, "domain": "test-domain",
        "trigger": {"signal": "conv_rate", "condition": "conv_rate < 0.5"},
        "activation_lag": "1d", "observation_window": "7d",
        "attribution": "holdout",
        "candidate_actions": [
            {"tool": "test_tool", "version": 1, "param_space": {}}],
        "expected_effect": {"signal": "conv_rate", "direction": "up",
                            "min_delta": 0.01},
    })
    # register_pack 是鸭子类型：迭代 .signals/.tools/.playbooks。
    pack = SimpleNamespace(signals=(), tools=(), playbooks=(pb,))
    reg = ToolRegistry()
    reg.register_pack(pack)
    assert reg.playbooks() == (pb,)


# ---------- 存量数据回填 v1（幂等） ----------

_MIGRATION_PATH = (Path(__file__).resolve().parents[1] / "alembic" /
                   "versions" / "20260817_0111_version_tables.py")


def _load_migration_module():
    spec = importlib.util.spec_from_file_location(
        "migration_0111_version_tables", _MIGRATION_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_backfill_v1_is_idempotent(tmp_path):
    """迁移里的 ``_backfill_v1`` 独立于 alembic 上下文（只吃一个普通
    Connection），这里直接连续调用两次验证幂等——不依赖 alembic 只跑一遍
    迁移这件事本身来证明「重跑安全」。"""
    db_path = tmp_path / "backfill.db"
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        with engine.begin() as conn:
            Base.metadata.create_all(conn)
        with engine.begin() as conn:
            conn.execute(text(
                "INSERT INTO agent_defs (id, tenant_id, name, description, "
                "instructions, model, tools, handoffs, as_tool, is_default, "
                "enabled) VALUES ('a1','t1','agent-x','','do x','gpt-4o',"
                "'[]','[]',0,0,1)"))
            conn.execute(text(
                "INSERT INTO skills (id, tenant_id, name, description, "
                "instructions, enabled) VALUES "
                "('s1','t1','skill-x','','do y',1)"))

        migration = _load_migration_module()
        with engine.begin() as conn:
            migration._backfill_v1(conn)
        with engine.begin() as conn:
            migration._backfill_v1(conn)   # 第二次：应当是纯粹的 no-op

        with engine.connect() as conn:
            agent_rows = conn.execute(text(
                "SELECT version FROM agent_versions "
                "WHERE entity_id='a1'")).all()
            skill_rows = conn.execute(text(
                "SELECT version FROM skill_versions "
                "WHERE entity_id='s1'")).all()
        assert [r[0] for r in agent_rows] == [1]
        assert [r[0] for r in skill_rows] == [1]
    finally:
        engine.dispose()


def test_backfill_v1_skips_entities_that_already_have_v1(tmp_path):
    """回填不应该覆盖「已经手工/提前写过 v1」的实体——幂等的另一半含义：
    不只是「不重复插入」，是「已有的版本行原样保留、不被静默改写」。"""
    db_path = tmp_path / "backfill2.db"
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        with engine.begin() as conn:
            Base.metadata.create_all(conn)
        with engine.begin() as conn:
            conn.execute(text(
                "INSERT INTO agent_defs (id, tenant_id, name, description, "
                "instructions, model, tools, handoffs, as_tool, is_default, "
                "enabled) VALUES ('a1','t1','agent-x','','current text',"
                "'gpt-4o','[]','[]',0,0,1)"))
            conn.execute(text(
                "INSERT INTO agent_versions (id, tenant_id, entity_id, "
                "version, content_snapshot, created_by, change_reason, "
                "created_at) VALUES ('v1','t1','a1',1,"
                "'{\"instructions\": \"pre-existing v1\"}','','',"
                "'2026-01-01 00:00:00')"))

        migration = _load_migration_module()
        with engine.begin() as conn:
            migration._backfill_v1(conn)

        with engine.connect() as conn:
            rows = conn.execute(text(
                "SELECT content_snapshot FROM agent_versions "
                "WHERE entity_id='a1'")).all()
        assert len(rows) == 1
        assert "pre-existing v1" in rows[0][0]
    finally:
        engine.dispose()
