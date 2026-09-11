"""三期批次 3A6-1：通用血缘边表 + 首批写入方（H8 冻结）。

覆盖任务清单：``record_edge``/``record_edge_sync`` 幂等（撞唯一约束静默
跳过，不是错误）/ 两个首批写入方端到端各一例（settler 结算产出
Outcome->Decision 边、version_models 版本更新产出 AgentVersion(n)->
AgentVersion(n-1) 边）/ ``edges_from``/``edges_to`` 查询原语 / ``EdgeType``
枚举覆盖输入文档 §28 Full Lineage 全环节的断言 / 租户隔离。
"""
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

# 注册 ERP 表到 Base.metadata（conftest 的 create_all 才能建出 erp_* 表，
# settler 的 decision.settled 事件落进 erp_outbox_events，与
# test_outcome_settler.py 同款先例）。
from MAPstore.backend.domain import erp_models  # noqa: F401
from thor.domain import version_models  # noqa: F401  激活 before_flush 监听器
from thor.domain.lineage_models import (EdgeType, FULL_LINEAGE_CHAIN,
                                       FULL_LINEAGE_EDGE_TYPES, LineageEdge)
from thor.domain.models import AgentDef
from thor.domain.models import AgentDecision, DecisionOutcome
from thor.domain.version_models import AgentVersion
from thor.intelligence.lineage import (LineageError, edges_from, edges_to,
                                      record_edge, record_edge_sync)
from thor.intelligence.outcome.resolvers import ResolvedSignal
from thor.intelligence.outcome.settler import OutcomeSettler

# 不设置模块级 pytestmark：pytest.ini 的 asyncio_mode=auto 已经会自动把
# ``async def test_*`` 识别为异步用例（本文件混有结构性同步用例，比如
# ``test_edge_type_covers_every_adjacent_pair_in_full_lineage_chain``，
# 逐个手工打 ``@pytest.mark.asyncio`` 才不会对同步用例产生多余的
# PytestWarning）。


# ---------------------------------------------------------------- fixtures

@pytest.fixture
async def session(db_engine):
    """裸 ORM 会话，用于直接测 ``record_edge``/``edges_from``/``edges_to``
    与 version_models 的自动落边（与 test_version_models.py 同款套路）。"""
    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    async with factory() as s:
        yield s


@pytest.fixture
async def db(db_engine, monkeypatch):
    """把 db_mod.SessionLocal 指到测试引擎——session_for(CATALOG)/
    session_for(PLATFORM) 在测试环境下都回落到同一个 sqlite 引擎，settler
    端到端流程需要这个（与 test_outcome_settler.py 同款套路）。"""
    from thor_platform import db as db_mod
    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    monkeypatch.setattr(db_mod, "SessionLocal", factory)
    return factory


class FakeResolver:
    domain = "commerce"

    def __init__(self, value: float):
        self.value = value

    async def observe(self, decision, *, now):
        return ResolvedSignal(value=self.value, spec=None)


SIGNAL = "commerce.test.signal"


async def _mk_decision(factory, *, tenant_id="t1", env="prod") -> str:
    async with factory() as s:
        d = AgentDecision(
            tenant_id=tenant_id, env=env, domain="commerce",
            agent_type="pricing_agent", source="playbook",
            playbook_id="commerce.reprice.v1", playbook_version=1,
            attribution_method="holdout", hypothesis="h", action="a",
            expected_signal=SIGNAL, expected_direction="down",
            expected_min_delta=100.0, status="executed",
            snapshot_json={"signals": {SIGNAL: 1000.0}},
            acted_at=datetime.utcnow() - timedelta(days=1))
        s.add(d)
        await s.commit()
        return d.id


# ---------------------------------------------------------------- record_edge 幂等

async def test_record_edge_is_idempotent_within_same_session(session):
    """撞唯一约束静默跳过、不是错误——两次调用同一 session，第二次靠
    SAVEPOINT 兜底，不牵连第一次已经写入的行。"""
    row1 = await record_edge(
        session, tenant_id="t1", src_type="outcome", src_id="o1",
        dst_type="decision", dst_id="d1",
        edge_type=EdgeType.OUTCOME_TO_DECISION)
    assert row1 is not None

    row2 = await record_edge(
        session, tenant_id="t1", src_type="outcome", src_id="o1",
        dst_type="decision", dst_id="d1",
        edge_type=EdgeType.OUTCOME_TO_DECISION)
    assert row2 is None

    await session.commit()
    rows = (await session.execute(select(LineageEdge))).scalars().all()
    assert len(rows) == 1
    assert rows[0].id == row1.id


async def test_record_edge_is_idempotent_across_commits(session):
    """更贴近真实调用方：两次调用之间真的 commit 过一次。"""
    row1 = await record_edge(
        session, tenant_id="t1", src_type="agent_version", src_id="v2",
        dst_type="agent_version", dst_id="v1",
        edge_type=EdgeType.AGENT_VERSION_SUPERSEDES)
    await session.commit()
    assert row1 is not None

    row2 = await record_edge(
        session, tenant_id="t1", src_type="agent_version", src_id="v2",
        dst_type="agent_version", dst_id="v1",
        edge_type=EdgeType.AGENT_VERSION_SUPERSEDES)
    await session.commit()
    assert row2 is None

    rows = (await session.execute(select(LineageEdge))).scalars().all()
    assert len(rows) == 1


async def test_record_edge_rejects_unknown_edge_type(session):
    with pytest.raises(LineageError):
        await record_edge(
            session, tenant_id="t1", src_type="outcome", src_id="o1",
            dst_type="decision", dst_id="d1", edge_type="not_a_real_type")


async def test_record_edge_rejects_empty_ids(session):
    with pytest.raises(LineageError):
        await record_edge(
            session, tenant_id="t1", src_type="outcome", src_id="",
            dst_type="decision", dst_id="d1",
            edge_type=EdgeType.OUTCOME_TO_DECISION)
    with pytest.raises(LineageError):
        await record_edge(
            session, tenant_id="t1", src_type="outcome", src_id="o1",
            dst_type="decision", dst_id="",
            edge_type=EdgeType.OUTCOME_TO_DECISION)


def test_record_edge_sync_is_idempotent(tmp_path):
    """同步路径（``before_flush`` 场景的替身）：先查后加，不依赖 flush/
    SAVEPOINT，见 ``agent.intelligence.lineage`` 模块 docstring。"""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from thor.domain.models import Base

    engine = create_engine(f"sqlite:///{tmp_path / 'lineage_sync.db'}")
    try:
        Base.metadata.create_all(engine)
        SyncSession = sessionmaker(bind=engine)
        with SyncSession() as s:
            row1 = record_edge_sync(
                s, tenant_id="t1", src_type="agent_version", src_id="v2",
                dst_type="agent_version", dst_id="v1",
                edge_type=EdgeType.AGENT_VERSION_SUPERSEDES)
            assert row1 is not None

            row2 = record_edge_sync(
                s, tenant_id="t1", src_type="agent_version", src_id="v2",
                dst_type="agent_version", dst_id="v1",
                edge_type=EdgeType.AGENT_VERSION_SUPERSEDES)
            assert row2 is None

            s.commit()
            rows = s.execute(select(LineageEdge)).scalars().all()
            assert len(rows) == 1
    finally:
        engine.dispose()


# ---------------------------------------------------------------- 写入方① settler

async def test_settlement_records_outcome_to_decision_edge(db):
    did = await _mk_decision(db, tenant_id="t-lineage")
    settler = OutcomeSettler(resolvers={"commerce": FakeResolver(value=700.0)})
    result = await settler.run_once()
    assert len(result.settled) == 1

    async with db() as s:
        outcome = await s.scalar(select(DecisionOutcome).where(
            DecisionOutcome.decision_id == did))
        assert outcome is not None

        edge = await s.scalar(select(LineageEdge).where(
            LineageEdge.edge_type == EdgeType.OUTCOME_TO_DECISION,
            LineageEdge.dst_id == did))
        assert edge is not None
        assert edge.src_type == "outcome"
        assert edge.src_id == outcome.id
        assert edge.dst_type == "decision"
        assert edge.tenant_id == "t-lineage"


async def test_settlement_lineage_edge_is_idempotent_across_ticks(db):
    """重入幂等——第二轮 tick 不该再扫到已结算的决策（settler 自身既有
    幂等闸），血缘边自然也不会重复；这里断言最终只有一条边。"""
    did = await _mk_decision(db, tenant_id="t-lineage2")
    settler = OutcomeSettler(resolvers={"commerce": FakeResolver(value=700.0)})
    await settler.run_once()
    await settler.run_once()

    async with db() as s:
        edges = (await s.execute(select(LineageEdge).where(
            LineageEdge.edge_type == EdgeType.OUTCOME_TO_DECISION,
            LineageEdge.dst_id == did))).scalars().all()
    assert len(edges) == 1


# ---------------------------------------------------------------- 写入方② version_models

async def test_version_update_records_agent_version_supersedes_edge(session):
    a = AgentDef(tenant_id="t1", name="agent-1", instructions="v1")
    session.add(a)
    await session.commit()

    # 第一次编辑：产出 version=1，没有前一版本可指，不该有边。
    a.instructions = "v2"
    await session.commit()
    edges = (await session.execute(select(LineageEdge).where(
        LineageEdge.edge_type == EdgeType.AGENT_VERSION_SUPERSEDES))).scalars().all()
    assert edges == []

    # 第二次编辑：产出 version=2，version=1 已存在，应该产出一条边。
    a.instructions = "v3"
    await session.commit()

    v1 = await session.scalar(select(AgentVersion).where(
        AgentVersion.entity_id == a.id, AgentVersion.version == 1))
    v2 = await session.scalar(select(AgentVersion).where(
        AgentVersion.entity_id == a.id, AgentVersion.version == 2))
    assert v1 is not None and v2 is not None

    edges = (await session.execute(select(LineageEdge).where(
        LineageEdge.edge_type == EdgeType.AGENT_VERSION_SUPERSEDES))).scalars().all()
    assert len(edges) == 1
    assert edges[0].src_type == "agent_version"
    assert edges[0].src_id == v2.id
    assert edges[0].dst_type == "agent_version"
    assert edges[0].dst_id == v1.id
    assert edges[0].tenant_id == "t1"


async def test_version_chain_edges_stay_consecutive_across_many_edits(session):
    a = AgentDef(tenant_id="t1", name="agent-2", instructions="v1")
    session.add(a)
    await session.commit()
    for i in range(2, 6):
        a.instructions = f"v{i}"
        await session.commit()

    versions = (await session.execute(select(AgentVersion).where(
        AgentVersion.entity_id == a.id).order_by(
        AgentVersion.version))).scalars().all()
    assert [v.version for v in versions] == [1, 2, 3, 4]

    edges = (await session.execute(select(LineageEdge).where(
        LineageEdge.edge_type == EdgeType.AGENT_VERSION_SUPERSEDES,
    ).order_by(LineageEdge.created_at))).scalars().all()
    assert len(edges) == 3  # v2->v1, v3->v2, v4->v3
    got_pairs = {(e.src_id, e.dst_id) for e in edges}
    want_pairs = {(versions[1].id, versions[0].id),
                 (versions[2].id, versions[1].id),
                 (versions[3].id, versions[2].id)}
    assert got_pairs == want_pairs


# ---------------------------------------------------------------- 五连问原语

async def test_edges_from_finds_forward_edges(session):
    await record_edge(session, tenant_id="t1", src_type="run", src_id="r1",
                      dst_type="trajectory", dst_id="traj1",
                      edge_type=EdgeType.RUN_TO_TRAJECTORY)
    await record_edge(session, tenant_id="t1", src_type="run", src_id="r1",
                      dst_type="trajectory", dst_id="traj2",
                      edge_type=EdgeType.RUN_TO_TRAJECTORY)
    await record_edge(session, tenant_id="t2", src_type="run", src_id="r1",
                      dst_type="trajectory", dst_id="traj-other-tenant",
                      edge_type=EdgeType.RUN_TO_TRAJECTORY)
    await session.commit()

    got = await edges_from(session, src_type="run", src_id="r1")
    assert {e.dst_id for e in got} == {"traj1", "traj2", "traj-other-tenant"}

    got_t1 = await edges_from(session, src_type="run", src_id="r1",
                              tenant_id="t1")
    assert {e.dst_id for e in got_t1} == {"traj1", "traj2"}


async def test_edges_to_finds_backward_edges(session):
    await record_edge(session, tenant_id="t1", src_type="outcome", src_id="o1",
                      dst_type="decision", dst_id="d1",
                      edge_type=EdgeType.OUTCOME_TO_DECISION)
    await record_edge(session, tenant_id="t1", src_type="trajectory",
                      src_id="traj1", dst_type="decision", dst_id="d1",
                      edge_type=EdgeType.TRAJECTORY_TO_DECISION)
    await session.commit()

    got = await edges_to(session, dst_type="decision", dst_id="d1")
    assert {e.edge_type for e in got} == {
        EdgeType.OUTCOME_TO_DECISION, EdgeType.TRAJECTORY_TO_DECISION}

    got_filtered = await edges_to(session, dst_type="decision", dst_id="d1",
                                  edge_type=EdgeType.OUTCOME_TO_DECISION)
    assert len(got_filtered) == 1
    assert got_filtered[0].src_id == "o1"


# ---------------------------------------------------------------- EdgeType 覆盖 §28

def test_edge_type_covers_every_adjacent_pair_in_full_lineage_chain():
    """输入文档 §28：User->Run->Trajectory->Outcome->Evaluation->Dataset->
    Training->Model->Agent Candidate->Experiment->Deployment->Run(循环)。
    逐个相邻对断言存在对应 edge_type（钩子「edge_type 枚举含全部 §28
    环节」的字面验收）。"""
    assert len(FULL_LINEAGE_EDGE_TYPES) == len(FULL_LINEAGE_CHAIN) - 1
    for i, edge_type in enumerate(FULL_LINEAGE_EDGE_TYPES):
        src_node, dst_node = FULL_LINEAGE_CHAIN[i], FULL_LINEAGE_CHAIN[i + 1]
        assert edge_type in EdgeType.ALL, (
            f"{src_node} -> {dst_node} 缺对应 edge_type")


@pytest.mark.parametrize("node_pair,edge_type", list(zip(
    zip(FULL_LINEAGE_CHAIN, FULL_LINEAGE_CHAIN[1:]), FULL_LINEAGE_EDGE_TYPES)))
def test_each_full_lineage_step_is_individually_asserted(node_pair, edge_type):
    """同一断言拆成逐环节参数化用例，任何一环缺失都能单独定位到是哪一环。"""
    assert edge_type in EdgeType.ALL
    assert isinstance(node_pair, tuple) and len(node_pair) == 2


def test_edge_type_also_covers_domain_decision_and_agent_version_concepts():
    """§28 抽象链路之外，batch3A-plan.md §8 3A6-1 行点名的三个具体值都要
    先占位：Trajectory->Decision（3A5 协调，本任务不消费）、
    Outcome->Decision（写入方①）、AgentVersion 谱系两值。"""
    for edge_type in (
            EdgeType.TRAJECTORY_TO_DECISION, EdgeType.OUTCOME_TO_DECISION,
            EdgeType.AGENT_VERSION_SUPERSEDES,
            EdgeType.AGENT_VERSION_HAS_COMPONENT):
        assert edge_type in EdgeType.ALL


def test_edge_type_values_are_unique():
    assert len(EdgeType.ALL) == len(set(EdgeType.ALL))


# ---------------------------------------------------------------- RLS / 租户隔离

def test_lineage_edges_carries_tenant_id_for_rls_auto_enrollment():
    """``app.infra.db.RLS_SQL`` 对全部带 ``tenant_id`` 列的基表动态扫描
    并启用 RLS——本表不需要额外代码接入，只要这一列存在即可（与
    ``test_version_models.py`` 同款结构性断言）。"""
    assert "tenant_id" in LineageEdge.__table__.columns


def test_lineage_edges_unique_constraint_declared():
    uniques = [c for c in LineageEdge.__table__.constraints
              if getattr(c, "columns", None) is not None
              and {col.name for col in c.columns} == {
                  "src_type", "src_id", "dst_type", "dst_id", "edge_type"}]
    assert uniques, "lineage_edges 缺 (src_type,src_id,dst_type,dst_id,edge_type) 唯一约束"


async def test_edges_are_scoped_per_tenant(session):
    await record_edge(session, tenant_id="t1", src_type="outcome", src_id="o1",
                      dst_type="decision", dst_id="d1",
                      edge_type=EdgeType.OUTCOME_TO_DECISION)
    await record_edge(session, tenant_id="t2", src_type="outcome", src_id="o2",
                      dst_type="decision", dst_id="d2",
                      edge_type=EdgeType.OUTCOME_TO_DECISION)
    await session.commit()

    t1_rows = (await session.execute(select(LineageEdge).where(
        LineageEdge.tenant_id == "t1"))).scalars().all()
    t2_rows = (await session.execute(select(LineageEdge).where(
        LineageEdge.tenant_id == "t2"))).scalars().all()
    assert {r.src_id for r in t1_rows} == {"o1"}
    assert {r.src_id for r in t2_rows} == {"o2"}


async def test_settlement_lineage_edge_is_tenant_scoped(db):
    did_t1 = await _mk_decision(db, tenant_id="tenant-a")
    did_t2 = await _mk_decision(db, tenant_id="tenant-b")
    settler = OutcomeSettler(resolvers={"commerce": FakeResolver(value=700.0)})
    await settler.run_once()

    async with db() as s:
        edge_t1 = await s.scalar(select(LineageEdge).where(
            LineageEdge.dst_id == did_t1))
        edge_t2 = await s.scalar(select(LineageEdge).where(
            LineageEdge.dst_id == did_t2))
    assert edge_t1.tenant_id == "tenant-a"
    assert edge_t2.tenant_id == "tenant-b"
