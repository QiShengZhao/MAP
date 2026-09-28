"""三期批次 3B0-2：``eval_cases`` 存量行迁入 ``eval_registry_cases``。

迁移号按 docs/phase3/parallel-plan.md §4 预分配表取自由池首号：0137。

链条校准（2026-08-17，3B 会话/Fable）：初版 down=0117 与并行 A 会话已校准
的 0111（down=0117）在 0117 上分叉成双头；按「后落地者重挂」惯例改挂
0116（3A0-5，A 链顶）。链条 0110→0117→0111→0116→0137 单头；号序≠链序，
先例见 0111 文件头注释与 parallel-plan §4。本迁移只依赖 0117 建的
``eval_registry_cases``，与 0111/0116 的内容（版本表 / window 列）无依赖，
挂其后仅为链形线性。

**为什么选 alembic 数据迁移而不是独立脚本**（对照
``backend/scripts/split_databases.py`` 的先例考虑过后否决）：
``split_databases.py`` 解决的是「同一张表跨物理库搬家」——源库和目标库
是两个不同的 engine/连接，脚本要处理连接管理、按 ``db_bindings`` 归属
筛表、批量流式拷贝这些跨库关注点。这里是完全不同的问题：源表
``eval_cases`` 和目标表 ``eval_registry_cases`` 在**同一个逻辑库**
（PLATFORM）、**同一次连接**里，要做的是字段级映射（旧列 → 新列/新表
belongs 的 JSON 快照键），不是搬运。这和本仓库其它「同库结构性变更 +
存量回填」的先例（如 ``20260814_0093_product_slug.py`` 的 slug 回填、
``20260813_0084_shipment_items.py`` 的运单明细回填）性质相同，理应用
同一种执行载体：alembic 数据迁移,而不是再造一个只用一次的独立脚本
——独立脚本还要额外解决"什么时候跑""跑没跑过"这些 alembic 链本身已经
免费提供的部署时序保证（迁移只在 upgrade 时跑一次,链位置即证据）。

实际的映射/幂等逻辑不写在这个文件里，委托给
``agent.intelligence.eval_registry.backfill.backfill_eval_registry_cases``
——同一份逻辑要被这里的 ``upgrade()`` 和
``integration/legacy/backend_tests/test_eval_cases_migration.py`` 共用，写两份会有「测试
过了、迁移文件里悄悄漂移」的风险（同 0084/``test_shipment_items.py``
的先例：迁移文件只做"在正确的时机以正确的连接调用一次"这件事）。

``upgrade()`` 对两张表都做 ``has_table`` 守卫——``eval_cases`` 理论上
在任何一条从空库跑起的链上都该存在（0001 的 create_all 建的），
``eval_registry_cases`` 由 0117 建；两张表都不存在的场景（比如仅升级
到 0117 之前的某个中间版本又反常调用本迁移）没有意义,直接跳过而不是
报错，与 0093/0117 的既有写法一致。

``downgrade()`` 刻意 no-op：本迁移插入的 ``eval_registry_cases`` 行与
3B0-2 双写路径（``agent.intelligence.eval_registry.capture.
capture_rejection_case``）在迁移跑完之后写入的行共用同一套 case_key
命名空间（``legacy_rejection:{decision_id}``）——迁移上线后的任意时刻，
没有办法只靠这张表自身的数据区分"这行是回填产生的"还是"这行是双写
产生的"，删除所有匹配这个前缀的行会连同双写路径在生产正常运行期间
写入的、代表**当前**驳回事件的数据一并删掉,这不是"撤销这次迁移"，
是破坏性数据丢失。诚实的 downgrade 是 no-op，不是伪装成安全的删除。
"""
from typing import Sequence, Union

from alembic import op
from sqlalchemy import inspect

revision: str = "0137"
down_revision: Union[str, None] = "0116"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    from thor.intelligence.eval_registry.backfill import (
        backfill_eval_registry_cases)

    bind = op.get_bind()
    insp = inspect(bind)
    if not insp.has_table("eval_cases") or not insp.has_table(
            "eval_registry_cases"):
        return
    backfill_eval_registry_cases(bind)


def downgrade() -> None:
    # 诚实的 no-op：见模块 docstring——回填行与 3B0-2 双写路径产生的行
    # 共用同一 case_key 命名空间，迁移完成后无法安全区分两者，删除
    # 会连同上线后产生的当前数据一起丢。不提供假装安全的删除路径。
    pass
