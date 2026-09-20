"""租户删除级联设计 + 执行器骨架（三期批次 3A6-2，ADR-21「删除级联」）。

== 层序：为什么是 PG → Doris → Lake，不是别的顺序 ==========================

1. **PG 先**：PG 是租户的活跃 OLTP 落点——只要 PG 里的行还在，产品侧的
   API/UI 就可能继续读到/写到它们。先清 PG 等于先切断"这个租户还在被
   实时访问"的可能性，是级联里唯一一步会立刻改变线上可观察行为的操作。
2. **Doris 次之**：Doris 是从 PG 派生的分析副本（routine load/批同步单向
   灌入，见 ``analytics/ingest/pg_sync.py``）。PG 清完之后再清 Doris，
   保证不会出现"Doris 已经删了，PG 那边的同步任务下一轮又把（本该消失的）
   行重新灌回来"的回退——pg_sync 是只读源反向推导，源头（PG）先净空，
   下游派生层再清理，方向上不会互相打架。
3. **Lake 最后**：Lake 是"不可变长存"的原始归档（ADR-21 记录的既定设计,
   见 ``app/infra/lake.py`` 模块 docstring），对象删除是级联里代价最高、
   最不可逆的一步（S3/MinIO 的对象删除没有回收站,``app/infra/lake.py``
   连 Object Lock 都没开——意味着**连误删的纠正性恢复都做不到**）。放在
   最后，保证只有前两层都已确认执行完毕、计划无误之后才会触碰这一层。

   三期 3A 收尾清单第⑤项（ADR-21 §6.6）起，Lake 层的 ``trajectories/`` 与
   ``events/`` 两条前缀（后者是这次修复的对象）已经真正接入
   ``execute_tenant_deletion``——不再是"只设计接口、不执行"。``Doris`` 仍
   维持 interface-only（本任务文件边界不含 Doris 执行代码，见 §6.5）。
   代码里的物理执行顺序是 PG（`_run()`）→ Lake（`_execute_lake_layer()`），
   与本节论证的层序一致；Doris 这一步"决定不执行"本身不占用执行顺序中的
   一步，只是在返回值 ``skipped_layers`` 里如实声明。

**不可逆性**：PG、Lake 两层在 ``dry_run=False`` 时都是真删（无 undo,
没有软删除标记,没有回收站——Lake 层甚至没有 Object Lock,连误删的纠正性
恢复都做不到，见上）。Doris 层维持只设计不执行（`skipped_layers` 恒含
`"doris"`）。调用方在真正执行前必须先跑一次 ``dry_run=True`` 核对预估
行数/对象数,这是本模块唯一的安全网,不是可跳过的建议步骤——对 Lake 层
而言,``dry_run=True`` 同样是一次真实的 ``list_prefix`` 调用(见
``app/infra/lake.py``),不是伪造的静态数字。

== 与 ``retention.py`` 的关系：两套独立的红线判断,不是同一份配置 ==========

``retention.py`` 的 ``RETENTION_TABLES`` 回答"哪些表允许按*时间*自动清理"
（明细可重推导、与 Doris 90 天热窗对齐）；本模块回答"一个*租户*被删除时,
这张表里属于它的行该怎么处理"——两个问题的答案不是同一张表清单（比如
``run_events`` 两边都算"安全",但 ``agent_decisions``/``decision_outcomes``
这类业务结论表在 retention.py 里连出现的资格都没有,在本模块里则会出现在
计划里、但标为"红线/需人工评审",不是完全不可见——删除级联的计划**必须**
让运营者看到"这张表有这个租户的数据、但工具选择不碰它",而不是让它从
清单里直接消失,后者才是真正的合规风险（"删除请求执行完了但没人知道这张
表没被处理"）。

== 未决问题①：Doris 通用漂移修复由谁负责（3A6-3 验收实证发现,协调者要求
本文件必须点名）===========================================================

**实证**：3A6-3 验收时发现 ``analytics/ingest/pg_sync.py`` 只做 upsert、
从不传播删除——PG 里删掉的行会永久留在 Doris。一条测试订单
（``total_cents=3702``）在 PG 删除后，Doris 的 ``ods_orders`` 仍留着它，
金额对账 PG=1314999 / Doris=1318701；连带 ``ods_order_items``/
``ods_products``/``dim_tenant``/``dim_user`` 与派生表 ``dwd_order_item_
detail`` 各有孤儿行，共 6 条（协调者已用一次性脚本清扫，非常态机制）。

**归属裁定（本文件给出,不是留白）**：区分两类漂移，各自不同的负责方——

- **稳态漂移**（任何时候、任何原因导致 PG 行被删,不限于租户删除请求本身
  ——比如运维手工清一条测试脏数据）：这是 pg_sync 管道本身"只增不减"的
  结构性缺陷,应该由 **pg_sync.py 增加一趟周期性"Doris 有而 PG 无则删"的
  对账清扫**来兜底（对每张已同步表按主键做存在性差集、删掉 Doris 侧多出
  的行）。这不在本任务文件边界内（``analytics/ingest/pg_sync.py`` 不是
  本批次允许改动的文件），但责任在这里明确记录、不留"没人负责"的空档。
- **删除级联触发的漂移**（本模块的范围）：一次租户删除请求知道**确切**
  是哪个 ``tenant_id``、清楚地知道要清哪些表——不应该依赖"等下一轮 pg_sync
  对账周期自然收敛"这种最终一致性,合规删除需要立即、可核实的执行证据。
  所以 ``build_doris_deletion_statements()``（本模块）直接产出针对该
  ``tenant_id`` 的 ``DELETE FROM <table> WHERE tenant_id = ...`` 语句
  ——**不**委托给 pg_sync 的对账清扫去"顺便"处理。

两条机制并存、不互相替代：pg_sync 的对账清扫兜底"所有其它原因造成的漂移"
（含未来任何新功能引入的 PG 删除路径）,本模块的 Doris 删除步骤只对"这次
删除请求点名的租户"负责。

== 未决问题②：``dwd_*`` 派生表必须与源表同批处理 ============================

协调者实证：孤儿行会"沉到下一层"——``dwd_order_item_detail`` 由
``ods_order_items JOIN ods_orders JOIN ods_products`` 物化而来
（``backend/analytics/ddl/004_dwd_tables.sql``）,如果只清 ODS 不清 DWD,
派生表会留下基于已删除源数据算出的孤儿行,且这行不会随下一次 DWD 物化
自动消失（该物化目前是一次性 INSERT ... SELECT,不是持续增量 upsert-and-
retract 的流水线）。本模块的应对：``DORIS_TENANT_SCOPED_TABLES`` 显式把
``dwd_order_item_detail`` 和它的源 ODS 表放在同一份删除语句清单里、同一次
执行,不依赖"源表清完、下游会自动跟着清"的假设（那个假设对这张表不成立）。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from enum import Enum

from sqlalchemy import delete, func, select

from thor.domain.models import MemoryItem, Message, RunEvent, uid
from thor.data.eventbus.schemas import ENV_VALUES
from thor_platform import db as db_mod
from thor.data import lake
from thor_platform.db_bindings import PLATFORM
from thor.intelligence.governance.retention import _DENYLIST_KEYWORDS

log = logging.getLogger("governance.deletion")


class DeletionScope(str, Enum):
    """``request_tenant_deletion`` 的 ``scope`` 参数取值。

    本批次只实现 ``FULL``（租户名下能被本模块识别到的全部数据）。更细的
    scope（比如"只删训练用数据、保留法定留存期内的交易归档"）是真实合规
    场景会需要的能力,但需要产品/法务先定义"细粒度删除"到底该覆盖哪些
    表——不是工程单方面能拍板的分类,本批次只把接口占位出来。
    """

    FULL = "full"


class Layer(str, Enum):
    PG = "pg"
    DORIS = "doris"
    LAKE = "lake"


class TargetStatus(str, Enum):
    """一个删除目标（表/前缀）在计划里的状态。"""

    #: 本批次真的能执行（目前只有三张 PG 表）。
    EXECUTABLE = "executable"
    #: 计划会估算并列出这个目标,但执行留给未来批次（Doris/Lake 全部,
    #: 以及 PG 里未被归入 EXECUTABLE 的表）。
    INTERFACE_ONLY = "interface_only"
    #: 命中红线关键字,或需要人工/法务评审才能决定怎么处理（比如交易/
    #: 资金/审计表的"删除 vs 匿名化 vs 按法定留存期延后删除"）——**永远不会
    #: 被本模块自动执行**,只是让运营者在计划里看得见"这张表有这个租户的
    #: 数据、工具选择不碰它",不是让它从清单里消失。
    EXCLUDED_RED_LINE = "excluded_red_line"


def _is_red_line(table_name: str) -> str | None:
    """命中 ``retention.py`` 同一份红线关键字返回命中的词,否则 ``None``。

    与 retention.py 共用同一份 ``_DENYLIST_KEYWORDS``——两个模块对"什么是
    红线表"的判断必须是同一个答案,不能各写一份然后悄悄漂移。
    """
    lowered = table_name.lower()
    return next((kw for kw in _DENYLIST_KEYWORDS if kw in lowered), None)


# ============================================================ PG 层 ======

@dataclass(frozen=True)
class PgTarget:
    table_name: str
    model: type | None
    tenant_column: str
    db_binding: str
    status: TargetStatus
    note: str

    def __post_init__(self) -> None:
        hit = _is_red_line(self.table_name)
        if self.status == TargetStatus.EXECUTABLE and hit is not None:
            raise AssertionError(
                f"PgTarget({self.table_name!r}) 不能标为 EXECUTABLE："
                f"命中红线关键字 {hit!r}（见 retention.py 红线一节）")


# 首批 EXECUTABLE：全部是"纯租户所有、不被任何未被本级联触碰的表以外键
# 引用"的表（三张互相之间也没有外键关系,任意顺序执行都安全,见模块
# docstring）。任何要新增 EXECUTABLE 目标的人,必须同时确认①不命中红线
# 关键字（构造期硬闸会拒绝）②不会在删除时打破仍然保留的表的外键约束。
PG_TARGETS: tuple[PgTarget, ...] = (
    PgTarget(
        table_name="run_events", model=RunEvent, tenant_column="tenant_id",
        db_binding=PLATFORM, status=TargetStatus.EXECUTABLE,
        note="Agent Runtime 事件流水,无外键依赖方，与 retention.py 同一张表"),
    PgTarget(
        table_name="messages", model=Message, tenant_column="tenant_id",
        db_binding=PLATFORM, status=TargetStatus.EXECUTABLE,
        note="messages.session_id -> sessions.id 是外键,但本批次不删 "
             "sessions 行,所以删 messages 不会违反该外键；反过来的顺序"
             "（先删 sessions）才会出问题,本批次不做那一步"),
    PgTarget(
        table_name="memory_items", model=MemoryItem, tenant_column="tenant_id",
        db_binding=PLATFORM, status=TargetStatus.EXECUTABLE,
        note="session_id/run_id 是裸字符串列,不是外键,删除不受其它表状态影响"),

    # ---- 代表性样本（不是穷举）：命中红线关键字,构造期即被拒绝当 EXECUTABLE，
    # 只能是 EXCLUDED_RED_LINE——留在计划里可见,不自动执行。
    PgTarget(
        table_name="usage_records", model=None, tenant_column="tenant_id",
        db_binding=PLATFORM, status=TargetStatus.EXCLUDED_RED_LINE,
        note="计费相关明细,是否需要按法定留存期延后删除需财务/法务判定"),
    PgTarget(
        table_name="billing_accounts", model=None, tenant_column="tenant_id",
        db_binding=PLATFORM, status=TargetStatus.EXCLUDED_RED_LINE,
        note="账号计费主档,红线（billing）"),
    PgTarget(
        table_name="agent_decisions", model=None, tenant_column="tenant_id",
        db_binding="catalog", status=TargetStatus.EXCLUDED_RED_LINE,
        note="业务决策结论,是 RSI 学习链的证据链一环,不宜随租户删除静默清空"),
    PgTarget(
        table_name="decision_outcomes", model=None, tenant_column="tenant_id",
        db_binding="catalog", status=TargetStatus.EXCLUDED_RED_LINE,
        note="红线（outcome）,同上"),

    # ---- 已知缺口（如实记录,不是穷举）：PG 四个逻辑库里带 tenant_id 的
    # 表还有约 70+ 张（见 thor_platform.db_bindings.TABLE_DB）,本批次没有对
    # 全部逐张分类——那是一个独立的、需要跨多个业务域负责人签字的普查
    # 任务,不是本任务能在文件边界内单方面完成的。本计划因此**不是**租户
    # 数据的完整清单,``DeletionPlan`` 的 ``known_incomplete=True`` 字段
    # 明确标注这一点,调用方不能把"这个计划执行完了"误读成"这个租户的
    # 数据已经从 PG 彻底清空"。
)


async def _count_pg_rows(session, model: type, tenant_column: str,
                         tenant_id: str) -> int:
    col = getattr(model, tenant_column)
    return int((await session.scalar(
        select(func.count()).select_from(model).where(col == tenant_id))) or 0)


# ============================================================ Doris 层 ===

# 直接可以用 ``DELETE FROM <table> WHERE tenant_id = :tenant_id`` 处理的
# Doris 表——涵盖全部 15 张 fact_*、6 张 ods_*、唯一一张 dwd_*（见模块
# docstring「未决问题②」，必须与源 ODS 表同批处理）、以及带 tenant_id 的
# 7 张 dim_*。**本批次未在活 Doris 上验证这条 DELETE 语句的真实执行效果**
# ——任务边界只要求 PG 层真删,Doris 层是 interface-only,如实记录。
DORIS_TENANT_SCOPED_TABLES: tuple[str, ...] = (
    "fact_agent_runs", "fact_trajectory_steps", "fact_model_calls",
    "fact_tool_calls", "fact_retrievals", "fact_handoffs", "fact_outcomes",
    "fact_evaluations", "fact_rewards", "fact_feedback", "fact_experiments",
    "fact_cost", "fact_failures", "fact_training_samples",
    "fact_domain_events",
    "ods_orders", "ods_order_items", "ods_products", "ods_inventory",
    "ods_customers", "ods_shop_funnel_events",
    "dwd_order_item_detail",
    "dim_tenant", "dim_agent", "dim_agent_version", "dim_workflow_version",
    "dim_skill", "dim_prompt_version", "dim_experiment",
)

# 已知不能套用同一模式的 Doris 表（如实记录,不是遗漏）：
#   dim_user：无 tenant_id 列——用户可能跨租户共享成员身份（见
#     thor_platform.db_bindings 对 tenant_members 的归属注释）,删除前必须先
#     经 PG tenant_members 反查该租户名下的用户 id、且确认这些用户不属于
#     其它租户才能删,本批次不处理。
#   dim_model / dim_model_version / dim_tool / dim_application：全局目录,
#     本就不含 tenant_id,天然不在删除范围内,不是缺口。
#   mv_tenant_daily_cost / mv_tenant_playbook_daily_hitrate：异步物化视图,
#     不支持直接 DELETE；源事实表（fact_model_calls/fact_outcomes）清理
#     后,下一次 REFRESH ON SCHEDULE（≤10 分钟）会自动重算,不需要额外
#     操作。
#   mv_model_daily_calls_failure_rate：GROUP BY 不含 tenant_id 的跨租户
#     聚合,单个租户的历史贡献无法单独定位删除,同样靠源表清理后的下一次
#     REFRESH 自然校正（不是精确的"立即归零",是渐进正确）。


async def build_doris_deletion_statements(tenant_id: str) -> tuple[str, ...]:
    """产出（不执行）本批次设计的 Doris 删除语句,供未来实现的执行器直接
    使用,也供 ``request_tenant_deletion`` 的计划展示。"""
    return tuple(
        f"DELETE FROM {table} WHERE tenant_id = '{tenant_id}'"
        for table in DORIS_TENANT_SCOPED_TABLES)


# ============================================================= Lake 层 ===

@dataclass(frozen=True)
class LakeTarget:
    bucket: str
    prefix_template: str
    status: TargetStatus
    note: str


LAKE_TARGETS: tuple[LakeTarget, ...] = (
    LakeTarget(
        bucket=lake.RAW_BUCKET, prefix_template="trajectories/{env}/{tenant_id}/",
        status=TargetStatus.EXECUTABLE,
        note="tenant_id 是路径显式一段（见 app/infra/lake.py 模块 "
             "docstring「不可变前缀约定」）,前缀删除可以精确定位单一租户"
             "不影响其它租户；env 遍历 thor.data.eventbus.schemas.ENV_VALUES"
             "（prod/sim）。三期 3A 收尾批次接入真实执行——"
             "thor.platform.infra.lake.list_prefix()/delete_prefix() 补上了"
             "object_storage.py 缺的『按前缀列出/删除对象』能力（ADR-21 "
             "§6.7），execute_tenant_deletion() 的 Lake 步骤对 EXECUTABLE "
             "目标真的会调用它们，不再只是接口占位。"),
    LakeTarget(
        bucket=lake.RAW_BUCKET, prefix_template="events/{env}/{tenant_id}/",
        status=TargetStatus.EXECUTABLE,
        note="ADR-21 §6.6 已解决：eventbus.event_archiver.event_archive_"
             "key() 从『(topic, env, 小时) 攒批,同一个 NDJSON 对象混装多个"
             "租户的事件行』改成『(topic, env, tenant_id, 小时) 攒批,"
             "tenant_id 是路径显式一段』，前缀删除不再需要读对象内容逐行"
             "过滤。topic 退到 tenant_id 之后，一个 events/{env}/"
             "{tenant_id}/ 前缀覆盖该租户在这个 env 下的全部 topic，不需要"
             "像 trajectories/ 之外再按 topic 单独枚举。存量（旧布局对象，"
             "路径里没有 tenant_id 段）由 thor.platform.infra.lake."
             "migrate_legacy_event_objects() 一次性重写迁移——迁移前的旧"
             "对象不落在这条新前缀下，这个目标的『可精确前缀删除』承诺只"
             "对迁移后（或本来就是新写入）的对象成立，迁移执行记录见"
             "ADR-21 §3。"),
    LakeTarget(
        bucket=lake.DATASETS_BUCKET, prefix_template="{tenant_id}/",
        status=TargetStatus.INTERFACE_ONLY,
        note="3E Dataset Factory 尚未写入该桶（本批次为空桶),路径约定尚"
             "未定案,先占位。"),
    LakeTarget(
        bucket=lake.MODELS_BUCKET, prefix_template="{tenant_id}/",
        status=TargetStatus.INTERFACE_ONLY,
        note="3E 训练产物尚未写入该桶,同上先占位。"),
)


async def _execute_lake_layer(tenant_id: str, *, dry_run: bool) -> dict[str, int]:
    """对 ``LAKE_TARGETS`` 里 ``status == EXECUTABLE`` 的目标执行前缀删除
    （或 ``dry_run=True`` 时只列举计数）——按 ``ENV_VALUES`` 展开
    ``prefix_template`` 成具体前缀（``trajectories/``/``events/`` 都是
    ``{root}/{env}/{tenant_id}/`` 同一种形状，见两个模块的 key 布局
    docstring）。``INTERFACE_ONLY``/``EXCLUDED_RED_LINE`` 目标一律跳过——
    与 PG 层 ``PG_TARGETS`` 只处理 ``EXECUTABLE`` 的既有纪律一致。

    返回 ``{"{bucket}/{prefix}": 对象数}``，供 ``ExecutionResult.lake_deleted``
    展示、供审计日志引用——不是只报一个总数的黑盒，运营者应该能看清"具体
    是哪个前缀删了多少个对象"。
    """
    results: dict[str, int] = {}
    for lt in LAKE_TARGETS:
        if lt.status != TargetStatus.EXECUTABLE:
            continue
        for env in sorted(ENV_VALUES):
            prefix = lt.prefix_template.format(env=env, tenant_id=tenant_id)
            if dry_run:
                count = len(await lake.list_prefix(lt.bucket, prefix))
            else:
                count = await lake.delete_prefix(lt.bucket, prefix)
            results[f"{lt.bucket}/{prefix}"] = count
    return results


# ========================================================= 计划 + 执行 ===

@dataclass(frozen=True)
class TargetPlanItem:
    layer: Layer
    name: str
    status: TargetStatus
    estimated_count: int | None  # None = 未估算/未知（Doris/Lake 层或红线表）
    note: str


@dataclass(frozen=True)
class DeletionPlan:
    plan_id: str
    tenant_id: str
    scope: DeletionScope
    requested_at: datetime
    items: tuple[TargetPlanItem, ...]
    #: 见 PG_TARGETS 末尾「已知缺口」——本计划覆盖的表是当前已分类的一个
    #: 子集,不是租户全部数据的穷举清单。永远是 True（本批次没有做到能把
    #: 它翻成 False 的全量普查),显式字段化是为了不让调用方靠"这个类型
    #: 没有反例"这种沉默假设去误判完整性。
    known_incomplete: bool = True

    def items_by_status(self, status: TargetStatus) -> tuple[TargetPlanItem, ...]:
        return tuple(i for i in self.items if i.status == status)


async def request_tenant_deletion(
        tenant_id: str, scope: DeletionScope = DeletionScope.FULL, *,
        session=None) -> DeletionPlan:
    """产出一份删除计划：三层各自要删什么、预估行数（PG 层真查,Doris/Lake
    层本批次不预估行数/对象数——见对应 TargetStatus,预估同样是留给未来
    执行器实现时一并做）。**不执行任何删除**,纯只读。

    ``session``：测试注入用,同 ``retention.sweep_table`` 的既有约定。
    """
    if not tenant_id or not tenant_id.strip():
        raise ValueError("request_tenant_deletion requires a non-empty tenant_id")
    if scope != DeletionScope.FULL:
        raise NotImplementedError(
            f"deletion scope {scope!r} is not implemented in this batch — "
            f"only DeletionScope.FULL is supported (see module docstring)")

    items: list[TargetPlanItem] = []

    async def _pg_items(sess) -> None:
        for t in PG_TARGETS:
            count = None
            if t.status == TargetStatus.EXECUTABLE and t.model is not None:
                count = await _count_pg_rows(sess, t.model, t.tenant_column,
                                             tenant_id)
            items.append(TargetPlanItem(
                layer=Layer.PG, name=t.table_name, status=t.status,
                estimated_count=count, note=t.note))

    if session is not None:
        await _pg_items(session)
    else:
        async with db_mod.session_for(PLATFORM) as sess:
            await _pg_items(sess)

    for table in DORIS_TENANT_SCOPED_TABLES:
        items.append(TargetPlanItem(
            layer=Layer.DORIS, name=table, status=TargetStatus.INTERFACE_ONLY,
            estimated_count=None,
            note="行级 DELETE 语句已设计（build_doris_deletion_statements），"
                 "本批次未执行、未预估行数"))

    for lt in LAKE_TARGETS:
        items.append(TargetPlanItem(
            layer=Layer.LAKE, name=f"{lt.bucket}/{lt.prefix_template}",
            status=lt.status, estimated_count=None, note=lt.note))

    plan = DeletionPlan(
        plan_id=uid(), tenant_id=tenant_id, scope=scope,
        requested_at=datetime.utcnow(), items=tuple(items))

    log.info(
        "governance.deletion.plan_created plan_id=%s tenant_id=%s scope=%s "
        "items=%d executable=%d interface_only=%d excluded_red_line=%d",
        plan.plan_id, tenant_id, scope.value, len(items),
        len(plan.items_by_status(TargetStatus.EXECUTABLE)),
        len(plan.items_by_status(TargetStatus.INTERFACE_ONLY)),
        len(plan.items_by_status(TargetStatus.EXCLUDED_RED_LINE)))
    return plan


@dataclass(frozen=True)
class ExecutionResult:
    plan_id: str
    tenant_id: str
    dry_run: bool
    pg_deleted: dict  # table_name -> 行数（dry_run 时是"将会删除"的预估数,与真删数字同一计数口径）
    lake_deleted: dict  # "{bucket}/{prefix}" -> 对象数（同上,dry_run 时是真实 list_prefix 计数）
    skipped_layers: tuple[str, ...]


async def execute_tenant_deletion(
        plan: DeletionPlan, *, dry_run: bool = True,
        session=None) -> ExecutionResult:
    """执行删除计划的 PG 层 + Lake 层，层序 PG → Lake（Doris 判定跳过夹在
    中间，不占用执行步骤，见模块 docstring「层序」一节三期 3A 收尾批次的
    补充说明）。

    只处理 ``plan.items`` 里 ``status == EXECUTABLE`` 的目标——PG 层是
    ``PG_TARGETS`` 里的三张表，Lake 层是 ``LAKE_TARGETS`` 里的
    ``trajectories/``/``events/`` 两条前缀（ADR-21 §6.6 修复后两者都已
    ``EXECUTABLE``，见 ``_execute_lake_layer``）。Doris 层**永远不会**被
    本函数执行，无论 ``dry_run`` 取值如何——``skipped_layers`` 如实反映
    这一点，调用方不应该把"这个函数返回了"误读成"三层都处理完了"。

    ``dry_run=True``（默认）：PG 只查计数、不删任何行、不开写事务；Lake
    只 ``list_prefix`` 计数、不删任何对象——两层的 dry-run 都是真实的只读
    调用，不是伪造数字。
    ``dry_run=False``：真删——PG 是
    ``DELETE FROM <table> WHERE tenant_id = :tid``（单表单事务）；Lake 是
    ``delete_prefix()``（S3 ``DeleteObjects`` 批量删）。两者皆不可 undo。
    调用方必须先看过 ``dry_run=True`` 的结果再决定要不要真删,这是本模块
    唯一的安全网。
    """
    executable = [t for t in PG_TARGETS if t.status == TargetStatus.EXECUTABLE]
    pg_deleted: dict = {}

    async def _run(sess) -> None:
        for t in executable:
            col = getattr(t.model, t.tenant_column)
            if dry_run:
                pg_deleted[t.table_name] = await _count_pg_rows(
                    sess, t.model, t.tenant_column, plan.tenant_id)
            else:
                result = await sess.execute(
                    delete(t.model).where(col == plan.tenant_id))
                await sess.commit()
                pg_deleted[t.table_name] = result.rowcount or 0

    if session is not None:
        await _run(session)
    else:
        async with db_mod.session_for(PLATFORM) as sess:
            await _run(sess)

    # Lake 排在 PG 之后执行——层序 PG → Doris(判定跳过) → Lake，见模块
    # docstring。不放进上面的 PG `_run()`：Lake 用的是独立的 S3 客户端,
    # 与 PG 的 DB 会话没有共享事务的必要,也不该让 Lake 的网络失败影响 PG
    # 那部分已经提交的删除的可见性判断。
    lake_deleted = await _execute_lake_layer(plan.tenant_id, dry_run=dry_run)

    result = ExecutionResult(
        plan_id=plan.plan_id, tenant_id=plan.tenant_id, dry_run=dry_run,
        pg_deleted=pg_deleted, lake_deleted=lake_deleted,
        skipped_layers=("doris",))

    log.info(
        "governance.deletion.executed plan_id=%s tenant_id=%s dry_run=%s "
        "pg_deleted=%s lake_deleted=%s skipped_layers=%s",
        result.plan_id, result.tenant_id, result.dry_run, result.pg_deleted,
        result.lake_deleted, result.skipped_layers)
    return result
