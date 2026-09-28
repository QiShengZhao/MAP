"""三期批次 3A0-5：Outcome 结算器窄通路。

覆盖 batch3A-plan.md §2.3 TASK 3A0-5「Tests First」的全部条目：到期结算/
未到期不动/重入幂等（Unique(decision_id,window)）/verdict 四态各一例/
feeds_rsi 仅 hit|miss 置 True/租户与 env 隔离，外加 Failure Cases（取数
失败→inconclusive+重试上限、驳回决策不结算）与 H2 冻结事件体字段断言。

verdict 判定用可控的 fake ``OutcomeResolver`` 隔离测试（不依赖
``EventSignalFeed`` 内部时序）；另有一个测试用真实
``CommerceOutcomeResolver`` + ``EventSignalFeed`` 跑通「真实观测源」链路
并顺带验证租户隔离（fake resolver 版本的隔离测试见
``test_tenant_isolation_with_fake_resolver``，两者互补）。
"""
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker

# 注册 ERP 表到 Base.metadata；真实 Commerce resolver 测试仍需要消费
# ERP-published events，但 outcome 的投递意图现在属于 PLATFORM。
from MAPstore.backend.domain import erp_models  # noqa: F401
from MAPstore.backend.domain.erp_models import ErpOutboxEvent
from thor.domain.models import (
    AgentDecision, AgentTrajectory, DecisionOutcome,
    DecisionOutcomeEventOutbox,
)
from thor.engine.contracts import NoiseModel, SignalSpec
from thor.intelligence.outcome import settler as settler_mod
from thor.intelligence.outcome.resolvers import ResolvedSignal, ResolverError
from integration.commerce.resolvers import CommerceOutcomeResolver
from thor.intelligence.outcome.settler import (ExogenousShock, OutcomeSettler,
                                              WINDOW_PRIMARY,
                                              register_exogenous_shock)
from MAPstore.services.shop_erp.events_internal_api import (
    DecisionSettledIn, decision_settled,
)


# ---------------------------------------------------------------- fixtures

@pytest.fixture(autouse=True)
def _isolate_module_state():
    """外生冲击注册表是进程内全局态，测试间必须清空，否则互相污染。"""
    settler_mod._reset_exogenous_shocks_for_tests()
    yield
    settler_mod._reset_exogenous_shocks_for_tests()


@pytest.fixture
async def db(db_engine, monkeypatch):
    """把 db_mod.SessionLocal 指到测试引擎——session_for(CATALOG)/
    session_for(PLATFORM) 在测试环境下都回落到同一个 sqlite 引擎（与
    ``client`` fixture 的既有套路一致，见 conftest.py）。"""
    from thor.core import db as db_mod
    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    monkeypatch.setattr(db_mod, "SessionLocal", factory)
    return factory


class FakeResolver:
    """受控的域 Resolver：verdict 判定测试不依赖 EventSignalFeed 的内部
    时序/窗口细节，只测 settler 自己的判定逻辑。"""

    domain = "commerce"

    def __init__(self, value: float | None = None,
                spec: SignalSpec | None = None,
                error: Exception | None = None):
        self.value = value
        self.spec = spec
        self.error = error
        self.calls = 0

    async def observe(self, decision, *, now):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return ResolvedSignal(value=self.value, spec=self.spec)


SIGNAL = "commerce.test.signal"


async def _mk_decision(factory, *, tenant_id="t1", env="prod",
                       domain="commerce", status="executed",
                       expected_signal=SIGNAL, expected_direction="up",
                       expected_min_delta=100.0, baseline: float | None = 0.0,
                       acted_at=None, activation_lag_sec=0,
                       observation_window_sec=0,
                       playbook_id="commerce.reprice.v1") -> str:
    signals = {} if baseline is None else {expected_signal: baseline}
    async with factory() as s:
        d = AgentDecision(
            tenant_id=tenant_id, env=env, domain=domain,
            agent_type="pricing_agent", source="playbook",
            playbook_id=playbook_id, playbook_version=1,
            attribution_method="holdout",
            hypothesis="test hypothesis", action="commerce.pricing.adjust",
            expected_signal=expected_signal,
            expected_direction=expected_direction,
            expected_min_delta=expected_min_delta,
            activation_lag_sec=activation_lag_sec,
            observation_window_sec=observation_window_sec,
            status=status, snapshot_json={"signals": signals},
            acted_at=acted_at or (datetime.utcnow() - timedelta(days=1)))
        s.add(d)
        await s.commit()
        return d.id


async def _outcome_for(factory, decision_id: str) -> DecisionOutcome | None:
    async with factory() as s:
        return await s.scalar(select(DecisionOutcome).where(
            DecisionOutcome.decision_id == decision_id))


async def _outbox_for(
        factory, decision_id: str) -> DecisionOutcomeEventOutbox | None:
    async with factory() as s:
        return await s.scalar(select(DecisionOutcomeEventOutbox).where(
            DecisionOutcomeEventOutbox.event_type == "decision.settled",
            DecisionOutcomeEventOutbox.aggregate_id == decision_id))


# ---------------------------------------------------------------- 到期 / 未到期

@pytest.mark.asyncio
async def test_due_decision_settles(db):
    did = await _mk_decision(db, baseline=1000.0, expected_direction="down",
                             expected_min_delta=100.0)
    settler = OutcomeSettler(resolvers={"commerce": FakeResolver(value=800.0)})
    result = await settler.run_once()

    assert result.candidates == 1
    assert len(result.settled) == 1
    assert result.settled[0].verdict == "hit"

    outcome = await _outcome_for(db, did)
    assert outcome is not None
    assert outcome.verdict == "hit"
    assert outcome.window == WINDOW_PRIMARY
    assert outcome.feeds_rsi is True


@pytest.mark.asyncio
async def test_not_due_decision_is_untouched(db):
    """settle_at 在未来的决策不该被扫到、不该产出任何行。"""
    did = await _mk_decision(
        db, baseline=1000.0, acted_at=datetime.utcnow(),
        observation_window_sec=999_999)  # 远未到期
    settler = OutcomeSettler(resolvers={"commerce": FakeResolver(value=1.0)})
    result = await settler.run_once()

    assert result.candidates == 0
    assert result.settled == []
    assert await _outcome_for(db, did) is None


# ---------------------------------------------------------------- 重入幂等

@pytest.mark.asyncio
async def test_reentrant_is_idempotent(db):
    did = await _mk_decision(db, baseline=1000.0, expected_direction="down",
                             expected_min_delta=100.0)
    resolver = FakeResolver(value=500.0)
    settler = OutcomeSettler(resolvers={"commerce": resolver})

    first = await settler.run_once()
    assert first.candidates == 1
    assert len(first.settled) == 1

    second = await settler.run_once()
    assert second.candidates == 0, "已结算的决策不该被再次选中"
    assert second.settled == []
    assert resolver.calls == 1, "resolver 不该为已结算的决策再被调用一次"

    async with db() as s:
        rows = (await s.scalars(select(DecisionOutcome).where(
            DecisionOutcome.decision_id == did))).all()
    assert len(rows) == 1, "重入不应产生第二行"

    outbox_rows_count = 0
    async with db() as s:
        outbox_rows_count = len((await s.scalars(
            select(DecisionOutcomeEventOutbox).where(
                DecisionOutcomeEventOutbox.aggregate_id == did,
                DecisionOutcomeEventOutbox.event_type
                == "decision.settled"))).all())
    assert outbox_rows_count == 1, "重入不应重复发 decision.settled 事件"


@pytest.mark.asyncio
async def test_unique_constraint_rejects_duplicate_window_row(db):
    """DB 层最后一道防线：直接违反 Unique(decision_id, window) 必须报错，
    不能被静默吸收——这是并发场景下真正兜底的那一层，不是摆设。"""
    did = await _mk_decision(db, baseline=0.0)
    async with db() as s:
        s.add(DecisionOutcome(
            decision_id=did, tenant_id="t1", env="prod", window=WINDOW_PRIMARY,
            settle_at=datetime.utcnow(), verdict="hit", feeds_rsi=True))
        await s.commit()
        s.add(DecisionOutcome(
            decision_id=did, tenant_id="t1", env="prod", window=WINDOW_PRIMARY,
            settle_at=datetime.utcnow(), verdict="miss", feeds_rsi=False))
        with pytest.raises(IntegrityError):
            await s.flush()


# ---------------------------------------------------------------- verdict 四态

@pytest.mark.asyncio
async def test_verdict_hit(db):
    did = await _mk_decision(db, baseline=1000.0, expected_direction="down",
                             expected_min_delta=100.0)
    settler = OutcomeSettler(resolvers={"commerce": FakeResolver(value=700.0)})
    result = await settler.run_once()

    outcome = await _outcome_for(db, did)
    assert result.settled[0].verdict == "hit"
    assert outcome.verdict == "hit"
    assert outcome.observed_delta == pytest.approx(-300.0)
    assert outcome.baseline_value == pytest.approx(1000.0)
    assert outcome.baseline_source == "history"
    assert outcome.feeds_rsi is True


@pytest.mark.asyncio
async def test_verdict_miss(db):
    """方向对但没过 min_delta 门槛 -> miss，不是 hit。"""
    did = await _mk_decision(db, baseline=1000.0, expected_direction="up",
                             expected_min_delta=100.0)
    settler = OutcomeSettler(resolvers={"commerce": FakeResolver(value=1050.0)})
    result = await settler.run_once()

    outcome = await _outcome_for(db, did)
    assert result.settled[0].verdict == "miss"
    assert outcome.verdict == "miss"
    # feeds_rsi 是 hit|miss 两态共用的准入闸——miss 同样是「确凿观测到没
    # 达到预期」的真实结论，一样要喂给 RSI；只有 inconclusive/confounded
    # 这两个「没法下结论」的状态才置 False。
    assert outcome.feeds_rsi is True


@pytest.mark.asyncio
async def test_verdict_inconclusive_after_retry_cap(db):
    """取数连续失败：未到重试上限前不落任何行，到达上限才转终态
    inconclusive（Failure Cases：Signals 取数失败 → inconclusive + 重试
    上限）。"""
    did = await _mk_decision(db, baseline=1000.0)
    resolver = FakeResolver(error=ResolverError("upstream signal unavailable"))
    settler = OutcomeSettler(resolvers={"commerce": resolver},
                             max_resolve_attempts=3)

    r1 = await settler.run_once()
    assert r1.candidates == 1
    assert r1.settled == [], "第 1 次失败不该落终态行"
    assert r1.still_retrying == 1
    assert await _outcome_for(db, did) is None

    r2 = await settler.run_once()
    assert r2.settled == [], "第 2 次失败仍在重试窗口内"
    assert await _outcome_for(db, did) is None

    r3 = await settler.run_once()
    assert len(r3.settled) == 1, "第 3 次（达上限）应转终态"
    assert r3.settled[0].verdict == "inconclusive"
    assert resolver.calls == 3

    outcome = await _outcome_for(db, did)
    assert outcome.verdict == "inconclusive"
    assert outcome.feeds_rsi is False
    assert outcome.observed_delta is None


@pytest.mark.asyncio
async def test_verdict_inconclusive_noise_floor(db):
    """噪声地板未过：即使方向/幅度看似达标，外部信号的
    min_detectable_effect 没过就是 inconclusive，不能算 hit（宁可丢样本，
    不可喂噪声——SignalSpec.is_detectable 的既有语义）。"""
    spec = SignalSpec(name=SIGNAL, domain="commerce", entity="test",
                      bucket="1d", unit="count", agg="last",
                      origin="external", source="fake",
                      noise=NoiseModel(kind="gaussian", scale=1.0,
                                       min_detectable_effect=500.0))
    did = await _mk_decision(db, baseline=1000.0, expected_direction="down",
                             expected_min_delta=50.0)
    settler = OutcomeSettler(
        resolvers={"commerce": FakeResolver(value=900.0, spec=spec)})
    result = await settler.run_once()

    outcome = await _outcome_for(db, did)
    assert result.settled[0].verdict == "inconclusive"
    assert outcome.verdict == "inconclusive"
    assert outcome.feeds_rsi is False
    assert outcome.observed_delta == pytest.approx(-100.0), \
        "噪声地板 inconclusive 仍要记录算出来的 delta，只是不采信"


@pytest.mark.asyncio
async def test_verdict_confounded_baseline_missing(db):
    did = await _mk_decision(db, baseline=None)  # 快照没捕获这个信号
    resolver = FakeResolver(value=123.0)
    settler = OutcomeSettler(resolvers={"commerce": resolver})
    result = await settler.run_once()

    outcome = await _outcome_for(db, did)
    assert result.settled[0].verdict == "confounded"
    assert outcome.verdict == "confounded"
    assert outcome.confounded_reason == "baseline_missing"
    assert outcome.feeds_rsi is False
    assert outcome.observed_delta is None
    assert resolver.calls == 0, "baseline 缺失是结构性问题，不该白打一次取数请求"


@pytest.mark.asyncio
async def test_verdict_confounded_exogenous_shock(db):
    acted = datetime.utcnow() - timedelta(days=1)
    did = await _mk_decision(db, baseline=1000.0, acted_at=acted)
    register_exogenous_shock(ExogenousShock(
        domain="commerce", reason="payment_outage_2026_08_16",
        starts_at=acted - timedelta(hours=1),
        ends_at=datetime.utcnow() + timedelta(hours=1)))
    resolver = FakeResolver(value=1.0)
    settler = OutcomeSettler(resolvers={"commerce": resolver})
    result = await settler.run_once()

    outcome = await _outcome_for(db, did)
    assert result.settled[0].verdict == "confounded"
    assert outcome.confounded_reason == "payment_outage_2026_08_16"
    assert outcome.feeds_rsi is False
    assert resolver.calls == 0


# ---------------------------------------------------------------- feeds_rsi 语义

@pytest.mark.asyncio
async def test_feeds_rsi_only_true_for_hit_or_miss(db):
    cases = [
        ("hit", 700.0, "down", 100.0, 1000.0),
        ("miss", 1050.0, "up", 100.0, 1000.0),
    ]
    for verdict, observed, direction, min_delta, baseline in cases:
        did = await _mk_decision(db, baseline=baseline,
                                 expected_direction=direction,
                                 expected_min_delta=min_delta)
        settler = OutcomeSettler(
            resolvers={"commerce": FakeResolver(value=observed)})
        await settler.run_once()
        outcome = await _outcome_for(db, did)
        assert outcome.verdict == verdict
        assert outcome.feeds_rsi is (verdict in ("hit", "miss"))

    # confounded：baseline 缺失
    did_c = await _mk_decision(db, baseline=None)
    settler = OutcomeSettler(resolvers={"commerce": FakeResolver(value=1.0)})
    await settler.run_once()
    assert (await _outcome_for(db, did_c)).feeds_rsi is False


# ---------------------------------------------------------------- Failure Cases

@pytest.mark.asyncio
async def test_rejected_decision_does_not_settle(db):
    did = await _mk_decision(db, status="rejected", baseline=1000.0)
    settler = OutcomeSettler(resolvers={"commerce": FakeResolver(value=1.0)})
    result = await settler.run_once()

    assert result.candidates == 0
    assert await _outcome_for(db, did) is None


@pytest.mark.asyncio
async def test_cancelled_decision_does_not_settle(db):
    did = await _mk_decision(db, status="cancelled", baseline=1000.0)
    settler = OutcomeSettler(resolvers={"commerce": FakeResolver(value=1.0)})
    result = await settler.run_once()

    assert result.candidates == 0
    assert await _outcome_for(db, did) is None


# ---------------------------------------------------------------- 租户 / env 隔离

@pytest.mark.asyncio
async def test_tenant_isolation_with_fake_resolver(db):
    """同一个信号名，两个租户各自独立判定——resolver 收到的是各自的
    decision，不会串号。"""
    resolver = FakeResolver()

    async def observe(decision, *, now):
        resolver.calls += 1
        # 按租户区分观测值，模拟「resolver 内部按 tenant_id 查」
        return ResolvedSignal(value=1500.0 if decision.tenant_id == "tenant-a"
                              else 1000.0, spec=None)
    resolver.observe = observe

    did_a = await _mk_decision(db, tenant_id="tenant-a", baseline=1000.0,
                               expected_direction="up",
                               expected_min_delta=100.0)
    did_b = await _mk_decision(db, tenant_id="tenant-b", baseline=1000.0,
                               expected_direction="up",
                               expected_min_delta=100.0)

    settler = OutcomeSettler(resolvers={"commerce": resolver})
    result = await settler.run_once()

    assert result.candidates == 2
    out_a = await _outcome_for(db, did_a)
    out_b = await _outcome_for(db, did_b)
    assert out_a.tenant_id == "tenant-a" and out_a.verdict == "hit"
    assert out_b.tenant_id == "tenant-b" and out_b.verdict == "miss"


@pytest.mark.asyncio
async def test_real_commerce_resolver_tenant_isolation(db):
    """真实观测源链路：CommerceOutcomeResolver + EventSignalFeed。

    只给 tenant-a 灌一条 order.refunded 事件，tenant-b 应该读到 0——证明
    EventSignalFeed 的按租户滚动窗聚合确实隔离，settler 没有另开旁路。
    """
    from integration.commerce.signal_feed import (SIGNAL_REFUNDED_CENTS,
                                                       EventSignalFeed)

    async with db() as s:
        s.add(ErpOutboxEvent(
            tenant_id="tenant-a", event_type="order.refunded",
            aggregate_type="order", aggregate_id="o1",
            idempotency_key="refund:o1:1", status="published",
            payload={"order_id": "o1", "refunded_cents": 500},
            published_at=datetime.utcnow()))
        await s.commit()

    feed = EventSignalFeed()
    from MAPstore.services.shop_catalog.signal_events import published_event_batch

    class CatalogSignalClient:
        async def published_signal_events(self, *, after_published_at="",
                                          after_id="", limit=500):
            cursor = datetime.fromisoformat(after_published_at) if after_published_at else None
            async with db() as session:
                return await published_event_batch(
                    session, after_published_at=cursor, after_id=after_id,
                    limit=limit)

    await feed.poll(CatalogSignalClient())

    did_a = await _mk_decision(db, tenant_id="tenant-a",
                               expected_signal=SIGNAL_REFUNDED_CENTS,
                               baseline=0.0, expected_direction="up",
                               expected_min_delta=100.0)
    did_b = await _mk_decision(db, tenant_id="tenant-b",
                               expected_signal=SIGNAL_REFUNDED_CENTS,
                               baseline=0.0, expected_direction="up",
                               expected_min_delta=100.0)

    settler = OutcomeSettler(
        resolvers={"commerce": CommerceOutcomeResolver(feed=feed)})
    await settler.run_once()

    out_a = await _outcome_for(db, did_a)
    out_b = await _outcome_for(db, did_b)
    assert out_a.verdict == "hit", "tenant-a 应该看到自己的退款事件"
    assert out_b.verdict == "miss", "tenant-b 不该看到 tenant-a 的退款事件"


@pytest.mark.asyncio
async def test_sim_decision_is_not_settled_against_prod_signals(db):
    """env 隔离：sim 决策不能被 CommerceOutcomeResolver 拿 prod 的
    EventSignalFeed 数据顶上——resolver 应显式拒绝，走 inconclusive，
    绝不能悄悄判出 hit/miss。"""
    did = await _mk_decision(db, env="sim", baseline=1000.0)
    settler = OutcomeSettler(
        resolvers={"commerce": CommerceOutcomeResolver()},
        max_resolve_attempts=1)
    result = await settler.run_once()

    outcome = await _outcome_for(db, did)
    assert result.settled[0].verdict == "inconclusive"
    assert outcome.verdict == "inconclusive"
    assert outcome.env == "sim"
    assert outcome.feeds_rsi is False


@pytest.mark.asyncio
async def test_env_rejected_by_resolver_directly():
    resolver = CommerceOutcomeResolver(feed=object())
    decision = AgentDecision(tenant_id="t1", env="sim", domain="commerce",
                             expected_signal="commerce.order.refunded_cents")
    with pytest.raises(ResolverError, match="env"):
        await resolver.observe(decision, now=datetime.utcnow())


# ---------------------------------------------------------------- AgentTrajectory 回填

@pytest.mark.asyncio
async def test_trajectory_outcome_verdict_is_backfilled(db):
    did = await _mk_decision(db, baseline=1000.0, expected_direction="down",
                             expected_min_delta=100.0)
    async with db() as s:
        s.add(AgentTrajectory(tenant_id="t1", env="prod", decision_id=did,
                              run_id="run-1", agent_type="pricing_agent"))
        await s.commit()

    settler = OutcomeSettler(resolvers={"commerce": FakeResolver(value=700.0)})
    await settler.run_once()

    async with db() as s:
        traj = await s.scalar(select(AgentTrajectory).where(
            AgentTrajectory.decision_id == did))
    assert traj.outcome_verdict == "hit"


# ---------------------------------------------------------------- H2 冻结事件体

@pytest.mark.asyncio
async def test_settled_event_body_has_frozen_h2_fields(db):
    did = await _mk_decision(db, tenant_id="t-h2", env="prod",
                             baseline=1000.0, expected_direction="down",
                             expected_min_delta=100.0)
    settler = OutcomeSettler(resolvers={"commerce": FakeResolver(value=700.0)})
    await settler.run_once()

    event = await _outbox_for(db, did)
    assert event is not None
    assert event.aggregate_type == "agent_decision"
    assert event.idempotency_key == f"decision.settled:{did}:{WINDOW_PRIMARY}"

    payload = event.payload
    # H2 冻结字段（8 个）——parallel-plan.md §5 H2，下游可依赖
    assert payload["decision_id"] == did
    assert payload["window"] == WINDOW_PRIMARY
    assert payload["verdict"] == "hit"
    assert payload["observed_delta"] == pytest.approx(-300.0)
    assert payload["baseline_value"] == pytest.approx(1000.0)
    assert payload["feeds_rsi"] is True
    assert payload["env"] == "prod"
    assert payload["tenant_id"] == "t-h2"


@pytest.mark.asyncio
async def test_settled_event_not_emitted_when_not_due(db):
    await _mk_decision(db, baseline=1000.0, acted_at=datetime.utcnow(),
                       observation_window_sec=999_999)
    settler = OutcomeSettler(resolvers={"commerce": FakeResolver(value=1.0)})
    await settler.run_once()

    async with db() as s:
        count = len((await s.scalars(
            select(DecisionOutcomeEventOutbox).where(
                DecisionOutcomeEventOutbox.event_type
                == "decision.settled"))).all())
    assert count == 0


class _RecordingEventClient:
    def __init__(self, failures: int = 0):
        self.failures = failures
        self.calls: list[dict] = []

    async def enqueue_decision_settled(self, **payload):
        self.calls.append(payload)
        if self.failures:
            self.failures -= 1
            raise RuntimeError("simulated ERP transport failure")
        return True


@pytest.mark.asyncio
async def test_outcome_event_relay_marks_rpc_delivery_sent(db):
    did = await _mk_decision(db, baseline=1000.0,
                             expected_direction="down")
    client = _RecordingEventClient()
    settler = OutcomeSettler(
        resolvers={"commerce": FakeResolver(value=700.0)},
        event_client=client)
    await settler.run_once()

    delivered = await settler.deliver_pending_events(
        now=datetime.utcnow() + timedelta(seconds=1))
    assert delivered == 1
    assert len(client.calls) == 1
    assert client.calls[0]["decision_id"] == did
    row = await _outbox_for(db, did)
    assert row.status == "sent"
    assert row.attempts == 1
    assert row.sent_at is not None


@pytest.mark.asyncio
async def test_outcome_event_relay_retries_without_duplicate_platform_row(db):
    did = await _mk_decision(db, baseline=1000.0,
                             expected_direction="down")
    client = _RecordingEventClient(failures=1)
    settler = OutcomeSettler(
        resolvers={"commerce": FakeResolver(value=700.0)},
        event_client=client)
    await settler.run_once()

    first_now = datetime.utcnow() + timedelta(seconds=1)
    assert await settler.deliver_pending_events(now=first_now) == 0
    failed = await _outbox_for(db, did)
    assert failed.status == "failed"
    assert failed.attempts == 1
    assert "simulated ERP" in failed.last_error

    assert await settler.deliver_pending_events(
        now=first_now + timedelta(seconds=2)) == 1
    sent = await _outbox_for(db, did)
    assert sent.status == "sent"
    assert sent.attempts == 2
    async with db() as s:
        rows = (await s.scalars(select(DecisionOutcomeEventOutbox).where(
            DecisionOutcomeEventOutbox.decision_id == did))).all()
    assert len(rows) == 1


@pytest.mark.asyncio
async def test_erp_receiver_materializes_retried_relay_once(db):
    did = await _mk_decision(db, tenant_id="t-rpc", baseline=1000.0,
                             expected_direction="down")
    settler = OutcomeSettler(
        resolvers={"commerce": FakeResolver(value=700.0)})
    await settler.run_once()
    relay = await _outbox_for(db, did)
    req = DecisionSettledIn(
        tenant_id="t-rpc", decision_id=did,
        idempotency_key=relay.idempotency_key, payload=relay.payload)

    # Simulate an ambiguous first response: the Platform retries the same DTO.
    async with db() as s:
        await decision_settled(req, db=s)
        await decision_settled(req, db=s)
    async with db() as s:
        events = (await s.scalars(select(ErpOutboxEvent).where(
            ErpOutboxEvent.tenant_id == "t-rpc",
            ErpOutboxEvent.idempotency_key == relay.idempotency_key))).all()
    assert len(events) == 1
    assert events[0].payload["decision_id"] == did


# ---------------------------------------------------------------- flag 开关

@pytest.mark.asyncio
async def test_tick_is_noop_when_flag_disabled(db, monkeypatch):
    from thor.core.config import settings
    from thor.intelligence.outcome.settler import run_outcome_settler_tick

    monkeypatch.setattr(settings, "OUTCOME_SETTLER_ENABLED", False)
    result = await run_outcome_settler_tick()
    assert result is None


def test_job_registered_in_scheduler_registry():
    from thor.scheduling import registry
    assert "outcome_settler_timer" in registry.background_job_names()
