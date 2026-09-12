"""统一工具与信号注册表。

一期的问题是**两套注册表**：``agent/runtime/tools.py`` 装通用开发工具（有脑无手），
``MAPstore/services/shop_erp/agent_tools.py`` 装 15 个业务工具（有手无脑），两套元数据、
两套审批、两套审计。本模块是收编后的目标形态。

**本模块不替换旧注册表**。旧的还在跑生产，迁移要双写并行 + 影子对比，
不做一次性替换。

三个设计取舍值得先说明：

1. **实例化而非类级全局**。旧注册表用类变量 ``_tools``，测试之间会互相污染，
   也无法同时装载两个 domain。这里改为实例持有。

2. **注册后 seal，之后不可变**。跨引用校验（preview 工具存在吗、补偿工具存在吗）
   必须等全部注册完才能做，所以需要一个明确的封口点。封口后再注册直接报错——
   运行期动态塞工具是审计噩梦。

3. **拒绝自动适配旧工具**。把 ``ToolDef`` 自动转成 ``ToolSpec`` 需要猜
   ``reversibility``，而这恰恰是**最不能猜**的字段：把 ``deploy_to_production``
   猜成 ``reversible``，就等于删掉了它的审批闸门。迁移必须逐个显式声明。
"""
from __future__ import annotations

import string
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Iterable

from thor.engine.contracts import (ContractError, DomainPack, Playbook,
                                    SignalSpec, ToolSpec)

Handler = Callable[..., Awaitable[Any]]


@dataclass(frozen=True)
class RegisteredTool:
    """一个工具的契约 + 执行体。

    ``handler`` 允许为 None：迁移期先把契约声明进来做校验，执行体后接。
    但 seal 时会拒绝——没有执行体的工具进不了生产。
    """

    spec: ToolSpec
    handler: Handler | None = None

    @property
    def key(self) -> tuple[str, int]:
        return self.spec.name, self.spec.version


class RegistryError(ContractError):
    """注册期校验失败。"""


class ToolRegistry:
    """按 ``(name, version)`` 索引；同名多版本并存，供历史轨迹回放。"""

    def __init__(self) -> None:
        self._tools: dict[tuple[str, int], RegisteredTool] = {}
        self._latest: dict[str, int] = {}
        self._signals: dict[str, SignalSpec] = {}
        # Playbooks are carried on DomainPack but were previously dropped at
        # registration (only tools/signals were kept).  Retaining them here lets
        # an authority-seeding step persist each Playbook to the ``playbooks``
        # table via ``version_models.write_playbook_version``.
        self._playbooks: list[Playbook] = []
        self._sealed = False

    # -------------------------------------------------------------- 注册

    def register(self, spec: ToolSpec, handler: Handler | None = None) -> None:
        self._guard_open()
        key = (spec.name, spec.version)
        if key in self._tools:
            raise RegistryError(
                f"tool {spec.name!r} v{spec.version} already registered")
        _validate_key_template(spec)
        self._tools[key] = RegisteredTool(spec=spec, handler=handler)
        if spec.version > self._latest.get(spec.name, 0):
            self._latest[spec.name] = spec.version

    def register_signal(self, spec: SignalSpec) -> None:
        self._guard_open()
        if spec.name in self._signals:
            raise RegistryError(f"signal {spec.name!r} already registered")
        self._signals[spec.name] = spec

    def register_pack(self, pack: DomainPack,
                      handlers: dict[str, Handler] | None = None) -> None:
        """装载一个 domain pack。``handlers`` 按工具名索引。"""
        handlers = handlers or {}
        for signal in pack.signals:
            self.register_signal(signal)
        for spec in pack.tools:
            self.register(spec, handlers.get(spec.name))
        self._playbooks.extend(pack.playbooks)

    def playbooks(self) -> tuple[Playbook, ...]:
        """已注册全部 domain pack 携带的 Playbook 列表。

        注册阶段原本只保留工具与信号、丢弃 Playbook；保留后，权威播种
        步骤可据此把每个 Playbook 持久化到 ``playbooks`` 版本表。
        """
        return tuple(self._playbooks)

    def seal(self) -> "ToolRegistry":
        """封口并做跨引用校验。封口后不可再注册。"""
        self._guard_open()
        problems: list[str] = []
        for reg in self._tools.values():
            problems.extend(self._cross_check(reg.spec))
            if reg.handler is None:
                problems.append(
                    f"{reg.spec.name} v{reg.spec.version}: no handler bound")
        if problems:
            raise RegistryError(
                "registry seal failed:\n  " + "\n  ".join(problems))
        self._sealed = True
        return self

    def _guard_open(self) -> None:
        if self._sealed:
            raise RegistryError(
                "registry is sealed; runtime mutation is not allowed")

    def _cross_check(self, spec: ToolSpec) -> list[str]:
        out: list[str] = []

        # 不可逆动作的 preview 必须是**只读**的。
        # 一个自身会改状态的 preview，等于让人在「预览」时就把事做了——
        # 这会把不可逆动作的审批闸门彻底架空，且没人会察觉。
        if spec.preview:
            preview = self._tools.get(
                (spec.preview, self._latest.get(spec.preview, 0)))
            if preview is None:
                out.append(
                    f"{spec.name}: preview {spec.preview!r} not registered")
            else:
                p = preview.spec
                if p.risk != "low" or p.reversibility != "reversible" \
                        or p.effect_signals:
                    out.append(
                        f"{spec.name}: preview {p.name!r} must be read-only "
                        f"(risk=low, reversible, no effect_signals) but is "
                        f"risk={p.risk}, {p.reversibility}, "
                        f"effects={list(p.effect_signals)}")

        if spec.compensation:
            comp = spec.compensation.tool
            if comp not in self._latest:
                out.append(f"{spec.name}: compensation {comp!r} not registered")

        for signal in spec.effect_signals:
            if signal not in self._signals:
                out.append(
                    f"{spec.name}: effect signal {signal!r} not registered")
        return out

    # -------------------------------------------------------------- 查询

    def get(self, name: str, version: int | None = None) -> RegisteredTool:
        if version is None:
            version = self._latest.get(name)
            if version is None:
                raise RegistryError(f"unknown tool: {name!r}")
        reg = self._tools.get((name, version))
        if reg is None:
            raise RegistryError(f"unknown tool: {name!r} v{version}")
        return reg

    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._latest))

    def signal(self, name: str) -> SignalSpec:
        try:
            return self._signals[name]
        except KeyError:
            raise RegistryError(f"unknown signal: {name!r}") from None

    def for_policy(self, policy: Any) -> "PolicyView":
        return PolicyView(self, policy)


class PolicyView:
    """租户策略下的工具视图。

    与旧注册表的 ``for_tenant`` 语义保持一致：``allowed_tools`` 为空表示不限制
    （而非「一个都不给」）。这个语义反直觉但已被生产依赖，不要顺手"修正"。
    """

    def __init__(self, registry: ToolRegistry, policy: Any) -> None:
        self._registry = registry
        self._policy = policy
        allowed = set(getattr(policy, "allowed_tools", None) or ())
        self._names = tuple(
            n for n in registry.names() if not allowed or n in allowed)

    @property
    def names(self) -> tuple[str, ...]:
        return self._names

    def schemas(self, only: Iterable[str] | None = None) -> list[dict]:
        """LLM 可见的工具 schema。

        ``only=None`` 表示不限定（策略白名单内全部）；``only=[]`` 表示显式限定
        为空（agent 未配置工具 → 不暴露任何工具）。这个区分沿用旧注册表。
        """
        picked = self._names if only is None else tuple(
            n for n in self._names if n in set(only))
        out = []
        for name in picked:
            spec = self._registry.get(name).spec
            out.append({"type": "function", "function": {
                "name": spec.name,
                "description": spec.description,
                "parameters": spec.input_schema,
            }})
        return out

    def requires_approval(self, name: str, variables: dict[str, Any]) -> bool:
        """契约声明的审批规则 ∪ 租户策略的强制审批名单。

        两者是**并集**不是覆盖：租户可以把不需审批的动作提为需审批，
        但不能把契约要求审批的动作降级——那会让不可逆动作绕过闸门。
        """
        spec = self._registry.get(name).spec
        if spec.approval.required(variables):
            return True
        forced = set(
            getattr(self._policy, "approval_required_tools", None) or ())
        return name in forced


def _validate_key_template(spec: ToolSpec) -> None:
    """幂等键模板必须至少含一个占位符，且占位符名合法。

    这条防的是一类隐蔽的正确性 bug：模板里的占位符若在运行期缺失并被静默
    替换为空，**两次不同的动作会得到同一个幂等键**，第二次会被当成重复而跳过。
    表现是「动作莫名其妙没执行」，且日志上看不出异常。
    """
    fields = [f for _, f, _, _ in string.Formatter().parse(spec.idempotency_key)
              if f]
    if not fields:
        raise RegistryError(
            f"tool {spec.name!r}: idempotency_key has no placeholder")
    for f in fields:
        if not f.replace("_", "").isalnum():
            raise RegistryError(
                f"tool {spec.name!r}: bad placeholder {f!r} in idempotency_key")


def render_idempotency_key(spec: ToolSpec, context: dict[str, Any]) -> str:
    """渲染幂等键。缺占位符**报错而非留空**——见 ``_validate_key_template``。"""
    try:
        return spec.idempotency_key.format(**context)
    except KeyError as e:
        raise RegistryError(
            f"tool {spec.name!r}: idempotency_key needs {e.args[0]!r} "
            f"but it is absent (silently blanking it would collide with "
            f"other calls and skip them as duplicates)") from None
