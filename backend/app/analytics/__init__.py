"""3A2-5：分析查询服务层雏形（3I2 Data API 的地基）。

与 ``backend/analytics/``（数据面：DDL + 摄取管道）分开——本包是服务面：
统一查询入口，强制拼 tenant_id + env 谓词，禁止调用方透传原始 SQL。
"""
