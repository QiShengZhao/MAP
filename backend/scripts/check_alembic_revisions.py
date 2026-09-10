"""CI 校验：扫描 alembic 迁移，防止重复 revision id 与多个 head。

防止类似「两个文件都声明 revision='0072'」导致 `alembic upgrade head`
报 Multiple head revisions 的回归（真实部署会失败，而 pytest 用 create_all 不触发）。

用法：python scripts/check_alembic_revisions.py [versions_dir]
退出码 0=通过，1=发现问题（并打印详情）。
"""
from __future__ import annotations

import os
import ast
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_DEFAULT_VERSIONS = os.path.normpath(os.path.join(_HERE, "..", "alembic", "versions"))

def _assignments(source: str) -> dict:
    """Read literal module assignments without executing a migration or its imports."""
    values = {}
    for node in ast.parse(source).body:
        targets = node.targets if isinstance(node, ast.Assign) else [node.target] if isinstance(node, ast.AnnAssign) else []
        for target in targets:
            if isinstance(target, ast.Name) and target.id in {"revision", "down_revision"}:
                values[target.id] = ast.literal_eval(node.value)
    return values


def _parse_down(source: str) -> list[str]:
    values = _assignments(source)
    if "down_revision" not in values:
        raise ValueError("missing down_revision assignment")
    value = values["down_revision"]
    if value is None:
        return []
    if isinstance(value, str) and value:
        return [value]
    if isinstance(value, (tuple, list)) and value and all(isinstance(v, str) and v for v in value):
        return list(value)
    raise ValueError("invalid down_revision literal")


def _scan(versions_dir: str):
    revs: dict[str, list[str]] = {}
    downs: dict[str, list[str]] = {}
    files = sorted(f for f in os.listdir(versions_dir) if f.endswith(".py") and f != "__init__.py")
    for fn in files:
        path = os.path.join(versions_dir, fn)
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        try:
            rev = _assignments(text).get("revision")
            if not isinstance(rev, str) or not rev:
                raise ValueError("missing or invalid revision assignment")
            parents = _parse_down(text)
        except (ValueError, SyntaxError, TypeError) as exc:
            raise ValueError(f"{fn}: {exc}") from exc
        revs.setdefault(rev, []).append(fn)
        downs[rev] = parents
    return revs, downs


def _heads(downs: dict[str, list[str]]) -> list[str]:
    all_down: set[str] = set()
    for v in downs.values():
        all_down.update(v)
    return [r for r in downs if r not in all_down]


def main() -> int:
    versions_dir = sys.argv[1] if len(sys.argv) > 1 else _DEFAULT_VERSIONS
    if not os.path.isdir(versions_dir):
        print(f"[error] 目录不存在: {versions_dir}")
        return 1
    try:
        revs, downs = _scan(versions_dir)
    except (ValueError, OSError) as exc:
        print(f"[FAIL] 迁移无法解析: {exc}")
        return 1

    problems = 0
    dups = {r: fs for r, fs in revs.items() if len(fs) > 1}
    if dups:
        problems += 1
        print("[FAIL] 发现重复 revision id:")
        for r, fs in dups.items():
            print(f"  - revision={r!r} 在 {len(fs)} 个文件: {fs}")

    heads = _heads(downs)
    if len(heads) > 1:
        problems += 1
        print(f"[FAIL] 存在多个 head（{len(heads)}）: {heads}")
    elif len(heads) == 1:
        print(f"[ok] 单一 head: {heads[0]}（共 {len(revs)} 个迁移）")
    else:
        print("[FAIL] 未找到任何 head（迁移链断裂）")
        problems += 1

    if problems:
        print("\n修复建议：保留其一，将其余重复 revision 重命名为唯一 id 并串接到链尾，"
              "确保仅一个 head。")
        return 1
    print("[ok] 迁移 revision 检查通过：无重复、单一 head。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
