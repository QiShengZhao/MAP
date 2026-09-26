# Commerce 商城分享爬虫规则归属实施计划

> 按已批准全拆分设计执行；只迁移 Catalog SEO 自有纯函数，不触及 Thor 运行时行为。

**Goal:** Catalog 的社交分享 UA 检测不再从 Thor 包导入，Commerce 镜像不再复制 Thor 中该文件。

**Architecture:** 将只被 Catalog SEO 使用的 `social_crawler.py` 移到 `MAPstore/services/shop_catalog/`，保持检测语义与返回值。Catalog Docker 阶段已复制完整 `shop_catalog` 包，基础运行阶段不再复制旧 Thor 文件。

**Tech Stack:** Python 3.12、pytest、Dockerfile 静态契约。

---

## Task 1：测试先行

- [x] 在 `MAPstore/tests/test_social_crawler_ownership.py` 断言新 Commerce 模块的 UA 识别行为及旧文件不再作为 Commerce 镜像 COPY 来源。
- [x] 运行测试确认因新模块不存在而失败。

## Task 2：迁移及回归

- [x] 用 `apply_patch` 将文件移入 Commerce，并改 `MAPstore/services/shop_catalog/seo.py` 与微服务 Dockerfile。
- [x] 跑所有关联测试、Compose 配置和边界扫描；同步根/Commerce README 与进展记录。
