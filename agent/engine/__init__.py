"""Agent 引擎层。

铁律：**本包内不得出现任何领域字面量**（"commerce" / "seo" / "sku" / "url" ...）。
领域差异一律由 Domain Pack 通过 contracts 里的契约取值表达。
CI 有 grep 断言守这条（tests/test_engine_purity.py，3A0-2 落地）。

分层见 docs/phase2/plan.md §0；契约签名见 docs/phase2/engine/domain-pack-contracts.md。
"""
