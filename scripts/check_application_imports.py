"""Read-only AST audit of forbidden Thor/Commerce Python source imports."""

import argparse
import ast
import json
from pathlib import Path


FORBIDDEN = {
    "thor": {"MAPstore", "thor_platform"},
    "MAPstore": {"thor", "thor_platform"},
}


def _imports(tree):
    importlib_names = {"importlib"}
    import_module_names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            importlib_names.update(
                alias.asname or alias.name
                for alias in node.names if alias.name == "importlib"
            )
        elif isinstance(node, ast.ImportFrom) and node.module == "importlib" and node.level == 0:
            import_module_names.update(
                alias.asname or alias.name
                for alias in node.names if alias.name == "import_module"
            )
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            yield node.lineno, node.module
        elif (isinstance(node, ast.Call) and node.args
              and isinstance(node.args[0], ast.Constant)
              and isinstance(node.args[0].value, str)):
            callee = node.func
            is_builtin = isinstance(callee, ast.Name) and callee.id == "__import__"
            is_import_module = isinstance(callee, ast.Name) and callee.id in import_module_names
            is_importlib = (
                isinstance(callee, ast.Attribute)
                and callee.attr == "import_module"
                and isinstance(callee.value, ast.Name)
                and callee.value.id in importlib_names
            )
            if is_builtin or is_importlib or is_import_module:
                yield node.lineno, node.args[0].value


def scan_repository(root):
    root = Path(root)
    records = []
    for owner, forbidden in FORBIDDEN.items():
        for path in (root / owner).rglob("*.py"):
            relative = path.relative_to(root).as_posix()
            try:
                tree = ast.parse(path.read_text(encoding="utf-8"), filename=relative)
            except SyntaxError as exc:
                records.append({
                    "file": relative, "line": exc.lineno or 0,
                    "target": "<syntax-error>",
                })
                continue
            for line, module in _imports(tree):
                if module.split(".", 1)[0] in forbidden:
                    records.append({"file": relative, "line": line, "target": module})
    return sorted(records, key=lambda row: (row["file"], row["line"], row["target"]))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--strict", action="store_true")
    args = parser.parse_args()
    records = scan_repository(args.root)
    print(json.dumps({"violation_count": len(records), "violations": records}))
    return 1 if args.strict and records else 0


if __name__ == "__main__":
    raise SystemExit(main())
