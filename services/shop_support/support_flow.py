"""客服工单状态机与优先级排序（纯函数，不依赖数据库）。

原实现只有 open / pending_customer / closed 三个状态，且 closed 是死胡同：
客服判断错误提前关单后，客户没有任何办法把对话续上，只能重开一张新工单，
上下文全部丢失。这里补上 resolved 与重开路径。
"""
from __future__ import annotations

OPEN = "open"                        # 新建，或客户已回复，等客服
PENDING_CUSTOMER = "pending_customer"  # 客服已回复，等客户
RESOLVED = "resolved"                # 客服认为已解决，客户可确认或重开
CLOSED = "closed"                    # 终态，但允许重开

ALL_STATUSES = (OPEN, PENDING_CUSTOMER, RESOLVED, CLOSED)
ACTIVE_STATUSES = (OPEN, PENDING_CUSTOMER)

TRANSITIONS: dict[str, frozenset[str]] = {
    OPEN: frozenset({PENDING_CUSTOMER, RESOLVED, CLOSED}),
    PENDING_CUSTOMER: frozenset({OPEN, RESOLVED, CLOSED}),
    RESOLVED: frozenset({OPEN, CLOSED}),
    CLOSED: frozenset({OPEN}),
}

PRIORITIES = ("low", "normal", "high", "urgent")
_PRIORITY_RANK = {p: i for i, p in enumerate(PRIORITIES)}

# 跨境默认 SLA：从建单起算的首响时限（小时，UTC 存储）
_SLA_HOURS = {"urgent": 4, "high": 12, "normal": 24, "low": 48}


def sla_hours(priority: str) -> int:
    return _SLA_HOURS.get(priority, _SLA_HOURS["normal"])


def sla_due_at(created_at, priority: str = "normal"):
    """首响截止时间（与 created_at 同 tz 语义，生产存 naive UTC）。"""
    from datetime import timedelta
    if created_at is None:
        return None
    return created_at + timedelta(hours=sla_hours(priority))


def can_transition(current: str, target: str) -> bool:
    return target in TRANSITIONS.get(current, frozenset())


def next_status_after_reply(current: str, by_agent: bool) -> str:
    """回复之后工单该落到哪个状态。

    回复本身就代表对话在继续，所以 resolved / closed 上的回复会把工单拉回
    活跃态——否则客户在已解决的单子里追问，客服侧看不到任何待办。
    """
    return PENDING_CUSTOMER if by_agent else OPEN


def priority_rank(priority: str) -> int:
    """urgent 最大。未知优先级按 normal 处理，不让脏数据把排序打乱。"""
    return _PRIORITY_RANK.get(priority, _PRIORITY_RANK["normal"])


def sort_key(ticket) -> tuple:
    """工单台的默认排序：先按优先级降序，再按最后回复时间降序。

    优先级由客户自己选，单靠它排序的话所有人都会选 urgent；因此活跃工单
    始终排在 resolved / closed 之前，避免高优先级的死单压住新问题。
    """
    status = getattr(ticket, "status", OPEN)
    active = 0 if status in ACTIVE_STATUSES else 1
    return (active, -priority_rank(getattr(ticket, "priority", "normal")),
            getattr(ticket, "last_reply_at", None) or
            getattr(ticket, "created_at", None))
