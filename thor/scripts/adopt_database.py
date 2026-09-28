"""Inspect, verify, then explicitly adopt a restored historical Thor database.

Supply only THOR_ADOPTION_DATABASE_ADMIN_URL; this command never loads live
settings. Inspect emits the schema/data inventory and reconciliation digest.
Verify/adopt require separately reviewed JSON manifest and backup, restore and
write-freeze receipts. The backup artifact must be locally available for hashing.
legacy_commerce is a no-read, no-runtime-grant archive, never an active registry.
No business DDL or data reconciliation is performed by adoption.
"""
from __future__ import annotations

import argparse
import importlib
import json
import os
from pathlib import Path
import pkgutil
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from alembic.config import Config
from alembic.script import ScriptDirectory
from thor.scripts import _database_adoption as protocol

Contract = protocol.Contract
LEGACY_SNAPSHOTS = protocol.LEGACY_SNAPSHOTS
digest = protocol.digest
file_digest = protocol.file_digest


def load_contract(owner="thor"):
    if owner != "thor":
        raise ValueError("this tool adopts Thor only")
    import thor.domain as domain
    from thor.core.db_base import Base
    from thor.core.db_bindings import LOGICAL_DBS, tables_of

    for module in pkgutil.iter_modules(domain.__path__):
        if module.name == "models" or module.name.endswith("_models") or module.name == "d5_roles":
            importlib.import_module("thor.domain." + module.name)
    owned = set().union(*(set(tables_of(owner_db)) for owner_db in LOGICAL_DBS))
    if set(Base.metadata.tables) != owned:
        raise ValueError("Thor runtime metadata and owner registry differ: " +
                         str(sorted(set(Base.metadata.tables) ^ owned)))
    config = Config()
    config.set_main_option("script_location", str(ROOT / "thor" / "alembic"))
    heads = ScriptDirectory.from_config(config).get_heads()
    if len(heads) != 1:
        raise ValueError("Thor adoption requires exactly one migration head")
    return Contract(owner="thor", metadata=protocol.owner_metadata(Base.metadata, owned),
                    target_revision=heads[0], runtime_roles=("agent_runtime",),
                    archival_schemas=("legacy_commerce",))


def _target(environ):
    forbidden = [name for name, value in environ.items()
                 if value.strip() and "DATABASE" in name and "URL" in name
                 and name != "THOR_ADOPTION_DATABASE_ADMIN_URL"]
    if forbidden:
        raise ValueError("adoption process must not receive other database credentials: " + str(sorted(forbidden)))
    if environ.get("DB_ALLOW_SHARED_FALLBACK", "false").lower() not in ("", "false", "0", "no", "off"):
        raise ValueError("DB_ALLOW_SHARED_FALLBACK must be false")
    value = environ.get("THOR_ADOPTION_DATABASE_ADMIN_URL", "").strip()
    if not value:
        raise ValueError("THOR_ADOPTION_DATABASE_ADMIN_URL is explicitly required")
    return value

def inspect_database(url, *, owner="thor", contract=None):
    return protocol.inspect_database(url, contract=contract or load_contract(owner))


def verify_database(url, manifest, backup, restore, freeze, *, owner="thor", contract=None):
    return protocol.verify_database(url, manifest, backup, restore, freeze,
                                    contract=contract or load_contract(owner))


def adopt_database(url, manifest, backup, restore, freeze, certificate, *, owner="thor", contract=None):
    return protocol.adopt_database(url, manifest, backup, restore, freeze, certificate,
                                   contract=contract or load_contract(owner))


def _json(path):
    value = json.loads(Path(path).read_text())
    if not isinstance(value, dict):
        raise ValueError("evidence document must be a JSON object")
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    # Thor is the only owner handled by this entrypoint.
    parser.add_argument("stage", choices=("inspect", "verify", "adopt"))
    parser.add_argument("--manifest")
    parser.add_argument("--backup-receipt")
    parser.add_argument("--restore-receipt")
    parser.add_argument("--freeze-receipt")
    parser.add_argument("--verification")
    args = parser.parse_args()
    try:
        url, owner = _target(os.environ), "thor"
        if args.stage == "inspect":
            result = inspect_database(url, owner=owner)
        else:
            paths = (args.manifest, args.backup_receipt, args.restore_receipt, args.freeze_receipt)
            if any(not path for path in paths):
                raise ValueError("manifest, backup, restore and source/target freeze receipts are required")
            evidence = tuple(_json(path) for path in paths)
            if args.stage == "verify":
                result = verify_database(url, *evidence, owner=owner)
            else:
                if not args.verification:
                    raise ValueError("adopt requires the separate verify certificate")
                result = adopt_database(url, *evidence, _json(args.verification), owner=owner)
        print(json.dumps(result, sort_keys=True, indent=2))
        return 0
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        print("database adoption blocked: " + str(exc), file=sys.stderr)
        return 1
    except Exception:
        # Driver diagnostics may include connection parameters or business data.
        print("database adoption blocked: database inspection/transaction failed; no successful adoption",
              file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
