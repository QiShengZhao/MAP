"""迁移链必须能从零跑到 head。

0001 用 Base.metadata.create_all 建**当前模型**的全部表，所以全新库跑到后面
的迁移时，那些表往往已经存在——不加存在性判断的 create_table / add_column
会直接炸掉整条链。这个坑真实发生过（0026），而单测用 create_all 建库、
根本不碰 alembic，红灯只在 CI 的 Postgres 任务里才出现，反馈链很长。
这里在单测阶段就跑一遍完整迁移。
"""
from contextlib import contextmanager
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect

ROOT = Path(__file__).resolve().parents[1]


def _config(db_path: Path) -> Config:
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "alembic"))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path.as_posix()}")
    return cfg


@contextmanager
def _inspector(db_path: Path):
    """用完必须 dispose：Windows 上还持有句柄的话临时目录清理会报占用。"""
    engine = create_engine(f"sqlite:///{db_path.as_posix()}")
    try:
        yield inspect(engine)
    finally:
        engine.dispose()


@pytest.fixture
def scratch_db(tmp_path, monkeypatch):
    path = tmp_path / "mig.db"
    # alembic/env.py 读的是 settings.DATABASE_URL，别让它连到真库
    monkeypatch.setenv("DATABASE_URL",
                       f"sqlite+aiosqlite:///{path.as_posix()}")
    return path


def test_upgrade_head_from_empty_database(scratch_db):
    command.upgrade(_config(scratch_db), "head")
    with _inspector(scratch_db) as insp:
        tables = set(insp.get_table_names())
        assert {"orders", "products", "support_tickets",
                "support_messages"} <= tables
        assert insp.get_columns("alembic_version")


def test_every_revision_applies_one_by_one(scratch_db):
    """逐级升级：某一级挂掉时能直接指出是哪一级，而不是只看到链断了。"""
    from alembic.script import ScriptDirectory

    cfg = _config(scratch_db)
    revisions = list(ScriptDirectory.from_config(cfg).walk_revisions())[::-1]
    assert len(revisions) > 20, "迁移数量异常，配置可能没读对"
    for rev in revisions:
        command.upgrade(cfg, rev.revision)


def test_support_tables_have_the_columns_the_model_expects(scratch_db):
    """模型加了列却忘了写迁移的话，生产会在第一次查询时 500。"""
    from app.domain.models import SupportMessage, SupportTicket

    command.upgrade(_config(scratch_db), "head")
    with _inspector(scratch_db) as insp:
        for model in (SupportTicket, SupportMessage):
            want = {c.name for c in model.__table__.columns}
            got = {c["name"] for c in insp.get_columns(model.__tablename__)}
            assert want <= got, (
                f"{model.__tablename__} 迁移后缺列：{sorted(want - got)}")


def test_migration_chain_has_exactly_one_head(scratch_db):
    """两个迁移撞同一个 revision 时，alembic 会出现多头。

    真实后果不只是 upgrade 失败：撞号的那条会被静默跳过——生产库版本号显示
    已经升到 0025，但 products.translations 这一列根本没建出来，而模型已经
    声明了它，部署上去每个商品查询都会 UndefinedColumn。
    """
    from alembic.script import ScriptDirectory

    script = ScriptDirectory.from_config(_config(scratch_db))
    heads = script.get_heads()
    assert len(heads) == 1, f"迁移链出现多头：{heads}"

    seen: dict[str, str] = {}
    for rev in script.walk_revisions():
        prev = seen.get(rev.revision)
        assert prev is None, (
            f"revision {rev.revision} 被 {prev} 和 {rev.path} 同时占用")
        seen[rev.revision] = rev.path
