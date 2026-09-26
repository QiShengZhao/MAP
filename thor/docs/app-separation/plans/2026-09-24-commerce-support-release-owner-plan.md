# Commerce Support schema 发布器归属实施计划

> 当前 main 上按已批准拆分设计执行；本计划仅移动 Support schema 发布入口，不声称 ORM Base、历史迁移或身份已独立。

**Goal:** Support 专属数据库的发布命令与源码由 Commerce 自己拥有，Commerce 镜像不再从 Thor 复制该发布器。

**Architecture:** 将原 `thor/scripts/support_schema_release.py` 的参数校验、advisory lock、角色检查和执行/核对逻辑原样移入 `MAPstore.services.shop_support.schema_release`。Compose 使用 `python -m` 调用，以服务本身的包路径解析；其他数据库/运行内核的归属保持原状。

**Tech Stack:** Python 3.12、SQLAlchemy async、pytest、Docker Compose。

---

## Task 1：入口契约

**Files:** `MAPstore/tests/test_support_release_ownership.py`, `backend/tests/test_shop_deployment_contract.py`

- [x] 写失败测试：新模块存在、`python -m MAPstore.services.shop_support.schema_release --help` 可运行，`run()` 在未注入专属管理凭据时拒绝，Commerce Dockerfile/Compose 引用新入口而非 Thor 脚本。
- [x] 运行定向测试，确认失败原因是入口尚未迁移。

## Task 2：迁移发布器与调用方

**Files:** `thor/scripts/support_schema_release.py`, `MAPstore/services/shop_support/schema_release.py`, `MAPstore/services/Dockerfile.microservice`, `docker-compose.shop.yml`, `backend/tests/test_shop_deployment_contract.py`

- [x] 用 `apply_patch` 将发布器移至 Commerce 包，保留现有 fail-closed 校验和 SQL 语义。
- [x] 删除 Dockerfile 对 Thor 脚本的 COPY，Compose 改为模块命令；旧脚本布局测试仅保留尚未迁移的 Order/ERP 发布器，新 Support 模块由自有测试覆盖。
- [x] 跑新旧定向测试，确认通过。

## Task 3：文档和门禁

**Files:** `README.md`, `MAPstore/README.md`, `thor/docs/app-separation/progress.md`

- [x] 如实说明只迁了发布器，不把独立 Base/迁移器写成已完成。
- [x] 运行 AST/构件边界扫描和 `git diff --check`，记录真实条数与未验收的镜像/数据库运行。
