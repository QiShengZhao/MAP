# Application Import Boundary Audit Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Produce a read-only, machine-readable baseline of Thor/Commerce Python source imports that violate the approved application boundary.

**Architecture:** A repository QA script parses imports with Python AST; it does not import either application or mutate source. Direct and literal dynamic imports are classified by source owner and target top-level package. `--strict` exits nonzero while violations remain, so CI can adopt it only after migration reaches zero.

**Tech Stack:** Python 3.12 standard library, pytest 9.

---

### Task 1: AST import inventory and strict gate

**Files:** Create `scripts/check_application_imports.py`; create `tests/test_application_imports.py`; modify `README.md`.

- [ ] **Write the failing test.** Use `tmp_path` to create `thor/entry.py` containing `from MAPstore.backend import domain`, `MAPstore/service.py` containing `import thor.execution`, and `MAPstore/core.py` containing `import thor_platform.db`. Import `scan_repository` from `scripts.check_application_imports` and assert the three sorted `(file, target)` pairs. Add `thor/own.py` with `import thor.api` and assert it is not reported. Also run the CLI with `--root <tmp_path> --strict` and assert exit 1 and JSON `violation_count == 3`.

```python
import importlib.util, json, subprocess, sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/check_application_imports.py"

def test_cross_application_imports_fail_strict_gate(tmp_path):
    for name, source in {
        "thor/entry.py": "from MAPstore.backend import domain\n",
        "thor/own.py": "import thor.api\n",
        "MAPstore/service.py": "import thor.execution\n",
        "MAPstore/core.py": "import thor_platform.db\n",
    }.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source)
    assert SCRIPT.is_file(), "boundary scanner must exist"
    spec = importlib.util.spec_from_file_location("boundary_scanner", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    records = module.scan_repository(tmp_path)
    assert [(r["file"], r["target"]) for r in records] == [
        ("MAPstore/core.py", "thor_platform.db"),
        ("MAPstore/service.py", "thor.execution"),
        ("thor/entry.py", "MAPstore.backend"),
    ]
    run = subprocess.run([sys.executable, str(SCRIPT), "--root", str(tmp_path), "--strict"], capture_output=True, text=True)
    assert run.returncode == 1
    assert json.loads(run.stdout)["violation_count"] == 3
```
- [ ] **Verify red.** Run `.venv/bin/python -m pytest -q tests/test_application_imports.py`; expect import failure because `scripts.check_application_imports` does not yet exist. The missing module is the behavior under test, not a missing dependency.
- [ ] **Implement the scanner.** Use `Path.rglob("*.py")` under only `thor/` and `MAPstore/`; `ast.parse` each source; inspect `ast.Import`, absolute `ast.ImportFrom`, and calls to `importlib.import_module`/`__import__` with a literal first string argument. Define `forbidden = {"thor": ("MAPstore", "thor_platform"), "MAPstore": ("thor", "thor_platform")}` and match only exact top-level package names. Return records `{"file": relative_path, "line": node.lineno, "target": module}` sorted by `(file,line,target)`. A parse error is itself a record with `target="<syntax-error>"` so a malformed source cannot silently pass.

```python
import argparse
import ast
import json
from pathlib import Path

FORBIDDEN = {"thor": {"MAPstore", "thor_platform"}, "MAPstore": {"thor", "thor_platform"}}

def _imports(tree):
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            yield node.lineno, node.module
        elif isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
            callee = node.func
            if (isinstance(callee, ast.Name) and callee.id == "__import__") or (isinstance(callee, ast.Attribute) and callee.attr == "import_module" and isinstance(callee.value, ast.Name) and callee.value.id == "importlib"):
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
                records.append({"file": relative, "line": exc.lineno or 0, "target": "<syntax-error>"})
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
```
- [ ] **Add CLI.** `argparse` accepts `--root` (default repo root from `__file__`) and `--strict`; print `json.dumps({"violation_count": len(records), "violations": records})`. Return 1 only in strict mode when count > 0, otherwise 0.
- [ ] **Verify green and baseline.** Run `.venv/bin/python -m pytest -q tests/test_application_imports.py`; then `.venv/bin/python scripts/check_application_imports.py --root .` and save counts to `thor/docs/app-separation/progress.md`. Run strict mode and record expected nonzero until migration removes all violations. Do not weaken it or claim a passing gate.
- [ ] **Document.** Update root `README.md` with the command, its current nonzero strict status, and the fact that this audits imports only; Docker, deployment, dynamic nonliteral imports and image contents still need separate gates.

### Task 2: Program checkpoint

**Files:** Modify `thor/docs/app-separation/plans/2026-09-23-separation-program.md` and `thor/docs/app-separation/task_plan.md`.

- [ ] Mark this as boundary gate 2a, not the entire split. The next independent gates are Docker COPY/image content, deployment upstreams, ORM metadata/migrations, and frontend cross-app source paths; each must be planned and tested before a release claim.
