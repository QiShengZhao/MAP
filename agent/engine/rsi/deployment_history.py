"""RSI 部署史仓储抽象（补 F-20 之后的验收缺口）。

**缺口是什么**：``pacing.py`` 的两条限速规则都读 ``PacingContext.history``，
但那份历史此前全靠调用方自己攒一份列表传进来——全仓没有任何一处代码在
apply 成功后真的把这次部署写回任何地方。后果是连续调用两次
``apply_threshold_proposal``（或其余三条窄通路），每一次 ``pacing`` 收到
的都是调用方现造的空历史，规则 1（重部署间隔）永远判「首次部署」天然
放行——限速闸形同虚设。

**这里只声明协议，不提供持久化实现**：真正的存储（内存/SQLAlchemy）不
属于引擎层该知道的事，这与 ``eval/e2e.py`` 的 ``Episode`` callable、
``rsi/apply.py`` 的 ``RebuildFn`` 同一边界原则——引擎定义「需要什么形状
的东西」，不知道也不该知道东西从哪来。``InMemoryDeploymentHistoryRepo``
是唯一的例外，它只是给测试/sim 用的最小实现，不接触任何 I/O。

**``pacing`` 参数在四条 apply 通路里仍然必填**，不因为有了 repo 就退化
成「apply 函数自己悄悄查表」——那样会让引擎写路径偷偷发起 I/O，削弱
「纯函数可测」的边界，也会让调用方看不到这次判定到底基于哪份历史。
``load_pacing_context`` 只是把「读某 env 的部署史 → 组装 PacingContext」
这两步收进一个函数，省掉调用方重复写这两行，构造出来的 ``PacingContext``
依然要显式传给 apply 函数的 ``pacing`` 形参。

**写回同理是调用方显式选择的**：四条 apply 通路新增的 ``history_repo``
形参默认 ``None``——不传就是当前行为（不持久化，与批次 F-20 落地时的
行为完全一致，不破坏任何既有调用点）；传了，apply 成功后才会调用
``repo.record()`` 追加一条记录。这不是「引擎自己决定要不要写库」，而是
调用方通过是否注入 repo 来声明「这次 apply 要不要计入部署史」。
"""
from __future__ import annotations

from datetime import datetime
from typing import Protocol

from agent.engine.rsi.pacing import DeploymentRecord, PacingContext, PacingPolicy


class DeploymentHistoryRepo(Protocol):
    """读某 env（可选按 tenant 隔离）的部署史；成功部署后追加一条记录。

    ``history()`` 按 env（+ tenant）取**全平台**历史，不按单个 resource
    （playbook/prompt/tool）预先过滤——pacing 规则 2（周上限）本就是
    「同 env 全平台」口径，过滤早了规则 2 就没法算；规则 1 的按
    resource 过滤留给 ``assert_pacing_allows`` 自己在拿到完整历史后
    再筛一次。
    """

    async def history(self, *, env: str, tenant_id: str = ""
                      ) -> tuple[DeploymentRecord, ...]:
        ...

    async def record(self, record: DeploymentRecord) -> None:
        ...


class InMemoryDeploymentHistoryRepo:
    """测试 / sim 用的最小实现：进程内列表，不接触任何 I/O。

    实例内数据跨调用持久（同一个 repo 对象被多次 ``history()``/
    ``record()`` 调用时，后一次能看见前一次写入的记录）——这是验证
    「apply 成功后立刻二次 apply 被 pacing 拦」这类端到端行为的关键，
    也是与生产 SQLAlchemy 实现共享同一份契约（``DeploymentHistoryRepo``）
    的意义所在：同一段调用代码，测试用这个、生产接真实持久化，行为
    以外的部分（读写的形状）完全一致。
    """

    def __init__(self) -> None:
        self._records: list[DeploymentRecord] = []

    async def history(self, *, env: str, tenant_id: str = ""
                      ) -> tuple[DeploymentRecord, ...]:
        return tuple(r for r in self._records
                     if r.env == env and r.tenant_id == tenant_id)

    async def record(self, record: DeploymentRecord) -> None:
        self._records.append(record)


async def load_pacing_context(
        repo: DeploymentHistoryRepo, policy: PacingPolicy, *,
        env: str, now: datetime, tenant_id: str = "") -> PacingContext:
    """从 ``repo`` 读某 env 的部署史，组装成 ``PacingContext``。

    调用方仍需把返回值显式传给 apply 函数的必填 ``pacing`` 参数——见
    模块 docstring：这不是让 apply 通路自己隐式查表。
    """
    history = await repo.history(env=env, tenant_id=tenant_id)
    return PacingContext(policy=policy, now=now, env=env, history=history)
