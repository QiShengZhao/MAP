"""Runner 的「session 纪律」注入点（批次F wave-6 任务O）。

背景（详见 F-17 精读结论）：``Runner._agent_loop`` 目前全程假设自己独占
一个 ``AsyncSession``——循环体内直接裸调 ``await db.commit()``，且不做任何
互斥保护。这在“一个 run 一个独立 session”的现状下没问题，但挡死了未来
workflow agent 节点想要完整复用 ``Runner`` 的路子：workflow 的 db session
是被 ``_db_lock`` 保护、多个协程共享的，如果 Runner 在共享 session 上裸
commit，会打乱 workflow 自己的事务边界，commit 时机也会和其他协程的未
flush 变更混在一起。

本模块只做「地基」：给 Runner 引入两个可插拔点，本身不改变任何默认行为。

- ``lock()``：返回一个 async context manager，包住一段需要在共享 session
  下互斥执行的 db 操作。默认实现是 ``contextlib.nullcontext()``——不加任何
  锁，进入/退出零开销，语义与「没有这层包装」完全一致。
- ``commit(db)``：执行一次「本轮工作完成，可以让外部看到」的动作。默认
  实现就是现在的 ``await db.commit()``。未来共享 session 场景下可以替换成
  「不提交，只 flush，交给外层统一 commit」的策略。
- ``commits_transaction``：声明 ``commit(db)`` 是否真的提交事务。Runner
  只会在该值为 true 且提交成功后发布事务内缓冲的运行事件；共享 session
  的 no-op/deferred discipline 必须显式设为 false。

``SessionDiscipline.exclusive()`` 是默认值，对应现行为：无锁、直接
commit。Runner 不显式传入 discipline 时用的就是这个实例，所以现在的调用方
（run worker 等）完全不需要改动。
"""

from __future__ import annotations

import contextlib
from dataclasses import dataclass, field
from typing import Awaitable, Callable, Protocol


class _LockFactory(Protocol):
    def __call__(self) -> contextlib.AbstractAsyncContextManager:
        ...


class _CommitFn(Protocol):
    async def __call__(self, db) -> None:
        ...


async def _default_commit(db) -> None:
    await db.commit()


def _default_lock() -> contextlib.AbstractAsyncContextManager:
    # nullcontext 自 3.10 起同时支持 `with` 和 `async with`（其
    # __aenter__/__aexit__ 是直接 no-op），本环境（3.12/3.13）已验证可用。
    return contextlib.nullcontext()


@dataclass(frozen=True)
class SessionDiscipline:
    """session 独占假设的可插拔化封装，见模块顶部说明。

    ``lock_factory``：每次需要互斥时调用一次，返回一个新的 async context
    manager（不能复用同一个实例反复 ``async with``，因为大多数锁实现只允许
    一次性获取/释放）。

    ``commit_fn``：替代裸 ``await db.commit()`` 的提交动作。

    ``commits_transaction``：commit_fn 返回时是否已形成可见事务边界。
    """

    lock_factory: Callable[[], contextlib.AbstractAsyncContextManager] = field(
        default=_default_lock)
    commit_fn: Callable[[object], Awaitable[None]] = field(default=_default_commit)
    commits_transaction: bool = True

    def lock(self) -> contextlib.AbstractAsyncContextManager:
        return self.lock_factory()

    async def commit(self, db) -> None:
        await self.commit_fn(db)

    @classmethod
    def exclusive(cls) -> "SessionDiscipline":
        """现行为：无锁直通 + 直接 commit。Runner 的默认值。"""
        return cls()
