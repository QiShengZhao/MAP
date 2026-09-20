-- 3A2-2：Doris 分析库。全部后续 DDL 都建在这个库下（apply_ddl.py 执行前
-- 先 CREATE DATABASE IF NOT EXISTS + USE，本文件本身也保留一份供人工核对/
-- 单独用 mysql 客户端跑时可复用）。
CREATE DATABASE IF NOT EXISTS thor_analytics;
