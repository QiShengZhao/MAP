"""Outcome 结算：``DecisionOutcome`` 的唯一写入方（3A0-5）。

学习链第一断点——``decision_outcomes`` 建表至今零写入方，``settle_at``
无人扫，``feeds_rsi`` 恒 False。本子包补上那条链路：扫到期未结算的
``AgentDecision`` → per-domain ``OutcomeResolver`` 取观测值 → 判 verdict
→ 写 ``DecisionOutcome`` → 回填 ``AgentTrajectory.outcome_verdict`` →
经 ERP outbox 发 ``decision.settled``。

模块划分：
- ``resolvers.py``：``OutcomeResolver`` 协议 + commerce 域实现。
- ``settler.py``：结算主逻辑（verdict 判定、批量扫描、事件发布）+
  background job 注册。
"""
