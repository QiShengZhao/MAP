"""保留集划分（docs/phase2/engine/eval-harness.md §6）。

约 ``held_out_ratio`` 比例的 case 对 RSI 迭代全程不可见，只在最终 gate 用——
RSI 无法针对它优化，是防过拟合的唯一保留集机制。

用 ``case.id`` 的稳定哈希分组，不用 ``random`` 模块：Eval 集会持续被生产
捕获（来源②）和仿真挖掘（来源③）注入新样本，若用基于顺序/计数的随机划分，
同一个 case 在集合规模变化后可能被重新分到另一组——held-out 集合本身
就不稳定，防过拟合的保证就没了。哈希划分只看 case 自身的 id，新增 case
不会打乱旧 case 的归属。
"""
from __future__ import annotations

import hashlib


def is_held_out(case_id: str, ratio: float, salt: str = "") -> bool:
    """是否划入保留集。``salt`` 用于在需要「换一批保留集」时整体重分（罕见）。"""
    if ratio <= 0:
        return False
    if ratio >= 1:
        return True
    digest = hashlib.sha256(f"{salt}:{case_id}".encode()).hexdigest()
    bucket = int(digest[:8], 16) / 0xFFFFFFFF
    return bucket < ratio


def split_cases(cases, ratio: float, salt: str = ""):
    """返回 ``(visible, held_out)`` 两个 tuple，划分依据见 ``is_held_out``。"""
    visible, held_out = [], []
    for c in cases:
        (held_out if is_held_out(c.id, ratio, salt) else visible).append(c)
    return tuple(visible), tuple(held_out)
