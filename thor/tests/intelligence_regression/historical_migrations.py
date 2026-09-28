"""Inspect frozen revision metadata without importing mixed Commerce revisions.

Alembic's normal graph loader imports every revision module. The archived
pre-split tree includes Commerce ORM imports, so read its literal graph fields
via AST and delegate execution only to the exact frozen revision under test.
No DDL is copied, rewritten, or substituted.
"""

import ast
from pathlib import Path
from types import SimpleNamespace

from alembic.script import Script, ScriptDirectory
from alembic.script.revision import RevisionMap
from alembic.util import load_python_file

REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
FROZEN_VERSIONS = REPOSITORY_ROOT / "integration/legacy/thor_alembic_versions"
_GRAPH_FIELDS = {"revision", "down_revision", "branch_labels", "depends_on"}


def _operation(path, name):
    def run(**kwargs):
        module = load_python_file(str(path.parent), path.name)
        return getattr(module, name)(**kwargs)

    return run


def frozen_script_directory():
    """Return the real archived Alembic graph with lazy, original DDL execution."""
    paths = sorted(FROZEN_VERSIONS.glob("*.py"))
    assert paths, "frozen revision inspection must not silently scan an empty path"
    revisions = []
    for path in paths:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        fields = {}
        for node in tree.body:
            if isinstance(node, ast.AnnAssign):
                targets = (node.target,)
            elif isinstance(node, ast.Assign):
                targets = node.targets
            else:
                continue
            for target in targets:
                if isinstance(target, ast.Name) and target.id in _GRAPH_FIELDS:
                    fields[target.id] = ast.literal_eval(node.value)
        if "revision" not in fields:
            continue
        module = SimpleNamespace(
            **fields, __doc__=ast.get_docstring(tree),
            upgrade=_operation(path, "upgrade"),
            downgrade=_operation(path, "downgrade"),
        )
        revisions.append(Script(module, fields["revision"], str(path)))

    # Use Thor's owner-only migration environment for SQLite connection setup.
    # The historical graph, not the active baseline graph, supplies revisions.
    scripts = ScriptDirectory(str(REPOSITORY_ROOT / "thor/alembic"),
                              version_locations=[str(FROZEN_VERSIONS)])
    scripts.revision_map = RevisionMap(lambda: iter(revisions))
    return scripts
