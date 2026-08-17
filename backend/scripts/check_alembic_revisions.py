"""CI 校验：扫描 alembic 迁移，防止重复 revision id 与多个 head。

防止类似「两个文件都声明 revision='0072'」导致 `alembic upgrade head`
报 Multiple head revisions 的回归（真实部署会失败，而 pytest 用 create_all 不触发）。

用法：python scripts/check_alembic_revisions.py [versions_dir]
退出码 0=通过，1=发现问题（并打印详情）。
"""
from __future__ import annotations

import os
import re
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_DEFAULT_VERSIONS = os.path.normpath(os.path.join(_HERE, "..", "alembic", "versions"))

_REV_RE = re.compile(r'revision\s*:\s*str\s*=\s*["\']([^"\']+)["\']')
# down_revision 可能跨多行（merge 元组的 `(` 换行），故取 down_revision 到
# branch_labels 之间的整段文本再抽取所有引号 id，兼容单值与元组。
#
# 必须要求紧跟的 `:`（真正的类型标注赋值语句 ``down_revision: Union[...] =
# ...``），不能只匹配 ``down_revision`` 这个词——迁移文件的模块 docstring
# 里经常会用 "down_revision=0110（……）" 这样的**行首**散文说明迁移号由来
# （如 0117/0137 两个文件），`\b` 版本的正则会在 docstring 里提前命中这行，
# 把从这里到下一个 "branch_labels" 之间的一大段文本（包括真正的赋值语句）
# 整段吞掉，`_QUOTED.findall` 再从这段被污染的文本里瞎抽引号包裹的子串，
# 产出的 down_revision 集合完全不对，进而让 `_heads` 把本该被消费掉的
# revision（如 0110）误判成 head。真实赋值语句在这仓库里无一例外都写成
# ``down_revision:``（有冒号）,散文提示写的是 ``down_revision=``（无冒号）
# ——用这一个字符的差异精确排除掉散文误命中,不用去改任何迁移文件的措辞。
_DOWN_RE = re.compile(r'^down_revision\s*:.*?(?=branch_labels)', re.S | re.M)
_QUOTED = re.compile(r'["\']([^"\']+)["\']')


def _parse_down(text: str) -> list[str]:
    m = _DOWN_RE.search(text)
    if not m:
        return []
    seg = m.group(0)
    if "None" in seg.split("=")[-1] and '"' not in seg:
        return []
    return _QUOTED.findall(seg)


def _scan(versions_dir: str):
    revs: dict[str, list[str]] = {}
    downs: dict[str, list[str]] = {}
    files = sorted(f for f in os.listdir(versions_dir) if f.endswith(".py"))
    for fn in files:
        path = os.path.join(versions_dir, fn)
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        rm = _REV_RE.search(text)
        if not rm:
            print(f"[skip] 无法解析 revision: {fn}")
            continue
        rev = rm.group(1)
        revs.setdefault(rev, []).append(fn)
        downs[rev] = _parse_down(text)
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
    revs, downs = _scan(versions_dir)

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
