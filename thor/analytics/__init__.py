"""三期 3A2/3A7：Doris 分析层（DDL + 摄取管道）。

与 ``app.analytics``（backend/app/analytics/，查询服务层）分开：本包是
数据面（建表 + 灌数据），``app.analytics`` 是服务面（对外查询、强制租户
谓词）。两者都不属于 engine/execution/intelligence 既有代码——见
docs/phase3/batch3A-plan.md 的边界表。
"""
