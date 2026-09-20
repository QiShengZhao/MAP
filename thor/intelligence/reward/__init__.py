"""Reward 计算窄通路（三期批次 3B3-2，docs/phase3/batch3B-plan.md §5）。

``EvalResult`` + ``DecisionOutcome`` → reward → ``reward_records``（PG 暂存，
D 线 3I 建 ``fact_rewards`` 前的落点，见 ``app.domain.reward_models.
RewardRecord``）。

模块划分：
- ``compute.py``：``compute_reward``（纯函数，按 ``RewardSpec.terms`` 算
  scalar + 分项，不碰会话）+ ``persist_reward``（幂等落
  ``reward_records``，这一个函数碰会话）。
"""
