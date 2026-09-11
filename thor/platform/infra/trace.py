"""请求关联标识（二期批次 B · B8-2）。

领域事件的信封里必须能回答「这件事是哪次请求引发的」。没有它，线上排查只能靠
时间戳对齐日志——一个租户并发下十单，就再也分不清哪条事件属于哪一单。

实现是一个 ``ContextVar``：HTTP 中间件在请求入口设一次，同一个协程栈里的任何
代码都读得到，不必把 trace_id 顺着十几层函数签名往下传。

**没有请求上下文时返回空字符串**（定时任务、后台循环、测试直调）。不在这里编
一个随机值——那会让「同一次请求」这个语义失真：两条本该关联的事件会拿到两个
不同的 id，看起来像是两次独立操作。后台任务要关联，应在任务入口显式
``set_trace_id(...)``。

⚠️ 与 ``AgentRun.trace_id`` / ``app.eventbus`` 的 trace 不是一回事：那边标识的是
一次引擎运行，这里标识的是一次 HTTP 请求。两套事件系统本就互不相通（batchB-plan
§10.1），别把两个 id 混用。
"""
from __future__ import annotations

import uuid
from contextvars import ContextVar

# 上游传进来的关联标识优先采用；这两个是最常见的入站头
INBOUND_HEADERS = ("x-request-id", "x-correlation-id")

_trace_id: ContextVar[str] = ContextVar("trace_id", default="")


def get_trace_id() -> str:
    """当前请求的关联标识；无上下文时为空字符串。"""
    return _trace_id.get()


def set_trace_id(value: str):
    """设置关联标识，返回 token 供调用方在退出时 reset。"""
    return _trace_id.set((value or "").strip()[:64])


def reset_trace_id(token) -> None:
    _trace_id.reset(token)


def new_trace_id() -> str:
    return uuid.uuid4().hex


def trace_id_from_headers(headers) -> str:
    """从入站请求头取关联标识；没有就新生成一个。

    采用上游传来的值，是为了让跨服务的一串调用共享同一个 id——自己另起一个
    等于把链路从中间截断。
    """
    for name in INBOUND_HEADERS:
        value = (headers.get(name) or "").strip()
        if value:
            return value[:64]
    return new_trace_id()