"""调度 job 注册器（parallel-plan §3 热点协议 #4，W0 一次性改造）。

改造前：``scheduler.py::main()`` 硬编码两类 job——「tick 阶段」函数按固定
顺序依次 ``await``，共享同一个 ``try/except``（任一失败，同一轮里排在它
后面的都不会跑）；「后台常驻」函数各自 ``asyncio.create_task()`` 一次，
自带 ``while True/sleep/except``。新增一个 job 就要去改这个文件本体——
这正是 parallel-plan 要消灭的热点（多条泳道都要挂 job，人人都去改同一个
函数体 = 二期事故的同款结构）。

改造后：``scheduler.py`` 只保留「调用哪些函数」这件事本身（仍在它自己
文件里定义那些函数——它们是它的历史行为，不是搬家），但「注册哪些函数」
变成对本模块 ``register(job)`` 的调用；``main()`` 不再逐个点名，只问注册器
「现在都有谁」。此后任何泳道要加定时任务：在自己包内建一个新模块，顶层
调用 ``register(Job(...))``，再把该模块的 import 加进
``app.scheduling.job_modules``（同样不是 scheduler.py）——``scheduler.py``
本体自此不再需要为新增 job 被编辑。

两种 job 的语义**逐字节保留改造前的行为**，不是「统一成一种再抽象」：

- ``kind="tick"``：``run_tick_jobs()`` 按注册顺序依次 ``await`` 每个 job 的
  ``fn()``，全程共享一个调用栈——某个 job 抛异常会中断这一轮里排在它后面
  的 tick job（调用方 ``scheduler.main()`` 的 ``try/except`` 包住整批调用，
  这点不变）。
- ``kind="background"``：``start_background_jobs()`` 对每个注册项各自
  ``asyncio.create_task(fn())`` 一次——job 自己的函数体负责自己的
  while True/sleep/异常处理，注册器不代管、不重复包一层。

重复注册同名 job 直接 fail loud（``ValueError``）——静默覆盖意味着「这个
名字后注册的那次生效，前一次消失且没人知道」，比报错更危险。
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Awaitable, Callable

JobFn = Callable[[], Awaitable[None]]

_KINDS = ("tick", "background")


@dataclass(frozen=True)
class Job:
    """一个可注册的调度任务。

    ``name`` 是注册表内的唯一键（跨 tick/background 两类共享同一命名
    空间，同名意味着「这是同一件事」，不允许两个不同 job 撞名）。
    ``fn`` 是零参 async 可调用——tick job 是「跑一次」，background job 是
    「跑起来（内部自己 loop）」，两者在类型上无法区分，靠 ``kind`` 分派。
    """

    name: str
    fn: JobFn
    kind: str = "background"


# 用 dict 而非 list：既要 O(1) 判重，又要保留插入顺序（Python 3.7+ dict
# 语义保证）——tick 阶段的调用顺序就是注册顺序，这是「行为逐字节等价」
# 里「顺序不变」的具体落点。
_jobs: dict[str, Job] = {}


def register(job: Job) -> None:
    if job.kind not in _KINDS:
        raise ValueError(
            f"unknown job kind {job.kind!r} for {job.name!r}, must be one "
            f"of {_KINDS}")
    if job.name in _jobs:
        raise ValueError(f"job already registered: {job.name!r}")
    _jobs[job.name] = job


def tick_jobs() -> tuple[Job, ...]:
    return tuple(j for j in _jobs.values() if j.kind == "tick")


def background_jobs() -> tuple[Job, ...]:
    return tuple(j for j in _jobs.values() if j.kind == "background")


def tick_job_names() -> tuple[str, ...]:
    return tuple(j.name for j in tick_jobs())


def background_job_names() -> tuple[str, ...]:
    return tuple(j.name for j in background_jobs())


async def run_tick_jobs() -> None:
    """按注册顺序依次跑完全部 tick job；某个抛异常会中断本轮剩余的——
    与改造前 ``scheduler.main()`` 里那串 ``await`` 硬编码顺序调用完全
    同一语义，调用方（``scheduler.main()``）仍然只包一层 ``try/except``。
    """
    for job in tick_jobs():
        await job.fn()


def start_background_jobs() -> list[asyncio.Task]:
    """对每个已注册的后台 job 各起一个 task；返回值仅供调用方持有强引用
    防 GC（改造前 ``main()`` 里 ``asyncio.create_task(...)`` 的返回值同样
    没被显式持有，事件循环仍会驱动——这里额外返回列表是纯粹的健壮性
    改进，不是行为变化）。
    """
    return [asyncio.create_task(job.fn()) for job in background_jobs()]


def _reset_for_tests() -> None:
    """测试专用：清空注册表。生产路径永不调用——真实 job 只在各自模块
    首次 import 时注册一次，进程生命周期内不需要也不应该被清空。
    """
    _jobs.clear()
