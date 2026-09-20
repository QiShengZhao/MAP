"""X 应用（domain pack）落地层。

引擎层（``agent.engine``）被 CI 禁止出现任何领域词汇（见
``tests/test_engine_contracts.py`` 的 AST 扫描）；领域侧的六件套契约实例、
仿真器与试点编排全部住在这里。每个子包 = 一个 domain，接入判据见
``agent.engine.contracts.DomainPack``：加新业务 ≈ 上架一个 pack，引擎 0 改动。
"""
