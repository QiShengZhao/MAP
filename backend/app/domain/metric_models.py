"""指标注册表（三期批次 3I0-1）。

背景与定位（batch3I-plan §2 TASK 3I0-1）：
    指标口径是 Authority——agent 信号、商家报表、实验平台三方同源。散在 12
    个统计端点的 SQL 里各自定义、互不一致（batch3I-plan §0 现状表），本模块
    统一口径为单一 Registry Authority，下游（Data API、SignalSpec、实验 Metric）
    全部按名引用。

表设计：
    - ``metric_specs``：指标当前态（名称/显示名/业务定义/口径 SQL/依赖表/所有者/版本/状态）
    - ``metric_versions``：口径历史快照（不可变，版本变更必须人审）

租户隔离设计：
    指标口径**不带 tenant_id 列**——它是平台级 Authority（全租户唯一口径），
    每个租户使用同一份指标定义与 SQL。这是设计决定而非遗漏。因此本表不会被
    ``RLS_SQL`` 的「带 tenant_id 列的表」扫描逻辑命中，属于平台表（同
    ``agent_versions``/``guard_targets``），迁移中不需额外编写 RLS 策略。

版本管理语义：
    ``metric_versions`` 记录的是"当前 active 的指标当前版本"。版本变更通路
    唯一：服务层 ``update_metric_calc()``，它强制产生 version+1 与新 Change Record。
    直接 UPDATE metric_specs.calc_sql 不加版本 = 静默做错事（batch3I-plan §2
    Domain Rules），服务层收口拦截这种路径。

循环依赖：
    当前模型下，指标只引用 Doris 表，不引用其它指标，因此循环依赖不可能发生。
    docstring 中明确这一限制；如果未来允许指标引用指标，构造期必须加环检测。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, Integer, JSON, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.domain.models import Base, now, uid


class MetricSpec(Base):
    """指标当前态：名称、口径定义、维度、依赖表、版本号。

    name 全局唯一（指标名是 Authority Identity），display_name 是前端展示名。
    current_version 总是最大版本号，动态查询时 MAX(version) 的结果——
    ``metric_versions`` 内不重复存储当前版本（版本表只记历史快照）。
    """
    __tablename__ = "metric_specs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    # 指标唯一标识（如 "gmv", "conversion_rate"）
    name: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    # 前端展示名（如 "GMV（成交总额）"）
    display_name: Mapped[str] = mapped_column(String(128))
    # 业务口径的中文描述
    business_definition: Mapped[str] = mapped_column(Text)
    # 口径 SQL（引用 Doris 表），如 SELECT SUM(total_cents) FROM ods_orders WHERE dt=?
    calc_sql: Mapped[str] = mapped_column(Text)
    # JSON 数组：声明的维度粒度列表，如 ["tenant","env","day"]
    # 说明：虽然本表不带 tenant_id，但指标可能按租户、环境等维度细分结果，
    # 这里声明消费方需要哪些维度来过滤/分组
    dimensions: Mapped[list[str]] = mapped_column(JSON, default=list)
    # JSON 数组：依赖的 Doris 表名列表，如 ["ods_orders", "ods_order_items"]
    depends_on_tables: Mapped[list[str]] = mapped_column(JSON, default=list)
    # 指标所有者（负责人名单或团队标识）
    owner: Mapped[str] = mapped_column(String(64), default="")
    # 当前生效的版本号（default 1），更新时由服务层自动递增
    current_version: Mapped[int] = mapped_column(Integer, default=1)
    # 状态：draft（草稿，可能口径不完整）/ active（生效中） / deprecated（已弃用）
    status: Mapped[str] = mapped_column(String(16), default="active", index=True)
    # 时间戳
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)


class MetricVersion(Base):
    """指标历史版本：口径变更的不可变快照。

    每一行记录一个历史版本（version >= 1）。版本变更时必须产生一行本表，
    包括 change_reason（人审记录）。(spec_id, version) 全局唯一。
    """
    __tablename__ = "metric_versions"
    __table_args__ = (
        UniqueConstraint("spec_id", "version", name="uq_metric_version_spec_ver"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    # 指向 metric_specs.id（不建物理 FK——本仓跨表引用惯例，见 lineage_models）
    spec_id: Mapped[str] = mapped_column(String(36), index=True)
    # 版本号（1, 2, 3, ...）
    version: Mapped[int] = mapped_column(Integer)
    # 该版本的口径 SQL 快照
    calc_sql: Mapped[str] = mapped_column(Text)
    # 该版本的业务定义快照
    business_definition: Mapped[str] = mapped_column(Text)
    # 该版本的维度快照
    dimensions: Mapped[list[str]] = mapped_column(JSON, default=list)
    # 该版本的依赖表快照
    depends_on_tables: Mapped[list[str]] = mapped_column(JSON, default=list)
    # 变更原因（**必填**）：记录为什么改变了口径
    change_reason: Mapped[str] = mapped_column(Text)
    # 变更者（用户/应用标识）
    created_by: Mapped[str] = mapped_column(String(64), default="")
    # 版本创建时间
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
