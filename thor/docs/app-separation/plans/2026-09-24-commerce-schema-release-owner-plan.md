# Commerce schema 发布器归属实施计划

> 按已批准的完全拆分设计执行；用户要求直接在当前 `main` 修改。本切片只迁移发布工具所有权，不冒称独立数据库/身份已经完成。

**目标：** Order/ERP 和产品类型发布命令由 `MAPstore` 自己承载；Commerce 发布镜像不再 COPY Thor 的发布脚本或 RLS 守卫。

**架构：** 将两份发布器放入 `MAPstore/scripts/`，Owner-scoped RLS 纯 SQL 守卫放入 `MAPstore/core/`。运行时以 `python -m MAPstore.scripts.*` 进入，Compose/K8s 与 Dockerfile 指向相同入口。Thor 旧拆库历史工具保留自己的 RLS 守卫，避免改写历史流程。

**技术：** Python 3.12、SQLAlchemy、pytest、Compose/K8s YAML、Dockerfile 静态边界审计。

## 文件映射

- `MAPstore/scripts/commerce_schema_release.py`：Order/ERP 发布、校验、安全 URL 检查。
- `MAPstore/scripts/product_types_schema_release.py`：Catalog/Order/ERP 增量产品类型发布。
- `MAPstore/core/owned_schema.py`：Commerce 自有 RLS DDL/校验。
- `MAPstore/services/Dockerfile.microservice`：Commerce 脚本和守卫的实际镜像路径。
- `docker-compose.yml`、`docker-compose.shop.yml`、`MAPstore/deploy/k8s-shop.yaml`：发布入口。
- `backend/tests/test_commerce_schema_release.py`、`backend/tests/test_product_types_schema_release.py`、`backend/tests/test_shop_deployment_contract.py`：新入口与 fail-closed 安全回归。
- `README.md`、`MAPstore/README.md`、`thor/docs/app-separation/progress.md`：如实同步。

## Task 1：先锁定新入口

1. 测试改为从 `MAPstore.scripts.commerce_schema_release` 和 `MAPstore.scripts.product_types_schema_release` 导入，并断言 Dockerfile 不再 COPY `thor/scripts/commerce_schema_release.py` 或 Thor RLS 文件。
2. 运行定向 pytest；必须因新模块不存在或旧 COPY 失败而红，不允许因测试语法错误误判。
3. 将文件迁入 Commerce，修正路径常量和导入，Compose/K8s 使用 `python -m`；Dockerfile 仅 COPY Commerce 发布器和守卫。
4. 运行相同 pytest；若失败先定位源头，不放宽安全校验。

## Task 2：验证与记录

1. 运行发布器/部署合同测试、AST/构件审计测试、`docker compose ... config --quiet`、`git diff --check`。
2. 更新根 README、Commerce README 和进度，列出严格门禁剩余违规以及 Docker/真实 PostgreSQL 未验证事实。
3. 不提交、不推送，直到整体拆分和所需门禁达到用户批准的完成条件。
