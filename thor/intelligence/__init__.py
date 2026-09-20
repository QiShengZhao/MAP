"""P 平台线：持久化服务（结算器 / EvalRegistry / Experiment / Dataset /
Model Registry / Governance / lineage），见 parallel-plan.md §1「P 泳道」。

本包按 Bounded Context 拆子包（outcome/experiment/dataset/training/models/
governance——parallel-plan.md §3-1），不是把所有东西塞进一个模块。3A0-5
只交付 ``outcome`` 子包；其余子包由后续任务各自建立。
"""
