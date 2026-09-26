from pathlib import Path
import subprocess


ROOT = Path(__file__).resolve().parents[1]


def test_route_smoke_source_is_owned_by_each_frontend():
    thor = (ROOT / "thor/webfront/scripts/route-smoke.ts").read_text()
    assert "MAPstore" not in thor
    assert 'from "../apps/console/src/navigation"' in thor

    commerce_path = ROOT / "MAPstore/webfront/scripts/route-smoke.ts"
    assert commerce_path.is_file()
    commerce = commerce_path.read_text()
    assert 'from "../apps/erp/src/navigation"' in commerce
    assert 'from "thor/' not in commerce


def test_commerce_navigation_contract_is_self_contained():
    frontend = ROOT / "MAPstore/webfront"
    contract = frontend / "apps/erp/src/lib/platform-commerce.contract.mjs"
    source = contract.read_text()
    assert "webfront/apps/console" not in source
    assert "thor/webfront" not in source
    run = subprocess.run(
        ["node", str(contract)], cwd=frontend, capture_output=True, text=True,
    )
    assert run.returncode == 0, run.stderr
