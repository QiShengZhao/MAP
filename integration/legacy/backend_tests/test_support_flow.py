"""工单状态机纯函数测试：不碰数据库，跑得快，边界写清楚。"""
import pytest

from MAPstore.services.shop_support import support_flow as flow


def test_closed_is_not_a_dead_end():
    """提前关单是客服最常见的误操作；不能重开就等于逼客户丢上下文重开一张。"""
    assert flow.can_transition(flow.CLOSED, flow.OPEN)


def test_closed_cannot_jump_straight_to_resolved():
    assert not flow.can_transition(flow.CLOSED, flow.RESOLVED)
    assert not flow.can_transition(flow.CLOSED, flow.PENDING_CUSTOMER)


def test_every_status_is_reachable_and_declared():
    assert set(flow.TRANSITIONS) == set(flow.ALL_STATUSES)
    reachable = {t for targets in flow.TRANSITIONS.values() for t in targets}
    assert reachable == set(flow.ALL_STATUSES)


def test_transitions_never_point_at_unknown_status():
    for src, targets in flow.TRANSITIONS.items():
        unknown = targets - set(flow.ALL_STATUSES)
        assert not unknown, f"{src} 指向未声明的状态 {unknown}"


def test_no_self_transition_declared():
    for src, targets in flow.TRANSITIONS.items():
        assert src not in targets, f"{src} 声明了自转移"


@pytest.mark.parametrize("current", flow.ALL_STATUSES)
def test_reply_always_lands_on_an_active_status(current):
    """在已解决/已关闭的单子里回复，必须把工单拉回活跃态。

    否则客服侧的待办列表看不到这条追问，客户等于对着空气说话。
    """
    for by_agent in (True, False):
        assert flow.next_status_after_reply(current, by_agent) \
            in flow.ACTIVE_STATUSES


def test_agent_reply_waits_on_customer_and_vice_versa():
    assert flow.next_status_after_reply(flow.OPEN, True) == flow.PENDING_CUSTOMER
    assert flow.next_status_after_reply(flow.PENDING_CUSTOMER, False) == flow.OPEN


def test_priority_rank_orders_urgent_highest():
    assert flow.priority_rank("urgent") > flow.priority_rank("high")
    assert flow.priority_rank("high") > flow.priority_rank("normal")
    assert flow.priority_rank("normal") > flow.priority_rank("low")


def test_unknown_priority_falls_back_to_normal():
    """脏数据不能把排序打乱，也不能排到 urgent 前面。"""
    assert flow.priority_rank("") == flow.priority_rank("normal")
    assert flow.priority_rank("超级紧急") == flow.priority_rank("normal")


class _T:
    def __init__(self, status, priority, last_reply_at):
        self.status, self.priority = status, priority
        self.last_reply_at = last_reply_at
        self.created_at = last_reply_at


def test_active_tickets_outrank_a_stale_urgent_one():
    """优先级由客户自选，所有人都会点 urgent；已关闭的高优先级单不能压住新问题。"""
    stale = _T(flow.CLOSED, "urgent", 1)
    fresh = _T(flow.OPEN, "low", 2)
    assert sorted([stale, fresh], key=flow.sort_key)[0] is fresh


def test_within_active_higher_priority_comes_first():
    low = _T(flow.OPEN, "low", 5)
    urgent = _T(flow.OPEN, "urgent", 1)
    assert sorted([low, urgent], key=flow.sort_key)[0] is urgent
