"""Repair payment-provider drift on existing Luna catalog products.

The repair is deliberately reference-scoped: only ``source + external_id``
rows from the supplied Luna manifest are eligible, and missing references are
reported rather than created.  It is a dry-run by default.

Production examples (inside the ``shop-catalog`` container)::

    INTERNAL_TOKEN=... \
      python MAPstore/scripts/repair_luna_catalog_payment_provider.py \
      --manifest MAPstore/ops/luna-catalog-products.json

    INTERNAL_TOKEN=... CATALOG_APPLY=1 \
      python MAPstore/scripts/repair_luna_catalog_payment_provider.py \
      --manifest MAPstore/ops/luna-catalog-products.json --apply
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_ROOT = Path(__file__).resolve().parent
if str(SCRIPT_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPT_ROOT))
from seed_luna_catalog_products import (  # noqa: E402
    SOURCE,
    api_config,
    request_json,
)


DEFAULT_MANIFEST = PROJECT_ROOT / "MAPstore" / "ops" / "luna-catalog-products.json"


def load_external_ids(path: Path, requested: list[str] | None = None) -> list[str]:
    rows: Any = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(rows, list):
        raise RuntimeError("Luna manifest must contain a JSON array")
    available = []
    for row in rows:
        if not isinstance(row, dict) or not str(row.get("external_id", "")).strip():
            raise RuntimeError("every Luna manifest row needs external_id")
        available.append(str(row["external_id"]).strip())
    if len(available) != len(set(available)):
        raise RuntimeError("Luna manifest contains duplicate external_id values")
    if requested:
        selected = list(dict.fromkeys(item.strip() for item in requested if item.strip()))
        unknown = sorted(set(selected) - set(available))
        if unknown:
            raise RuntimeError(f"external_id not present in manifest: {','.join(unknown)}")
        return selected
    return available


def run_repair(*, manifest: Path, external_ids: list[str] | None = None,
               apply: bool = False) -> dict[str, Any]:
    base, headers, tenant_id = api_config()
    ids = load_external_ids(manifest, external_ids)
    result = request_json(
        "POST", f"{base}/internal/catalog/products/payment-provider-repair",
        headers,
        {"tenant_id": tenant_id, "source": SOURCE,
         "external_ids": ids, "payment_provider": "stripe", "apply": apply},
    )
    if result.get("missing_external_ids"):
        result["complete"] = False
    else:
        result["complete"] = True
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument(
        "--external-id", action="append", dest="external_ids",
        help="repair only this manifest external_id; repeat for a narrow batch",
    )
    parser.add_argument("--apply", action="store_true",
                        help="persist repairs; also requires CATALOG_APPLY=1")
    args = parser.parse_args()
    if args.apply and os.environ.get("CATALOG_APPLY") != "1":
        raise SystemExit("refusing to write: set CATALOG_APPLY=1")
    result = run_repair(manifest=args.manifest,
                        external_ids=args.external_ids, apply=args.apply)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if not result.get("complete", False):
        raise SystemExit("repair scope incomplete: inspect missing_external_ids")


if __name__ == "__main__":
    main()
