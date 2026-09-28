#!/usr/bin/env python3
"""Phase 4H local release-hardening audit.

This is an audit gate, not a deployment tool.  It only reads repository files or
runs local, non-destructive checks.  A missing proof is a failure: the script
does not turn a keyword match into a release approval and never probes a
production URL or prints a secret.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
VENV_PYTHON = ROOT / ".venv-test" / "bin" / "python"
PYTHON = str(VENV_PYTHON if VENV_PYTHON.exists() else Path(sys.executable))
PYTEST = str(ROOT / ".venv-test" / "bin" / "pytest") if (ROOT / ".venv-test" / "bin" / "pytest").exists() else "pytest"

passed: list[str] = []
blocked: list[str] = []


def check(name: str, condition: bool, detail: str) -> None:
    if condition:
        passed.append(name)
        print(f"PASS  {name}: {detail}")
    else:
        blocked.append(name)
        print(f"BLOCKED  {name}: {detail}")


def read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return ""


def run(
    command: list[str],
    *,
    cwd: Path = ROOT,
    timeout: int = 120,
    env_vars: dict[str, str] | None = None,
) -> tuple[int, str]:
    try:
        result = subprocess.run(
            command,
            cwd=cwd,
            env=env_vars if env_vars is not None else os.environ.copy(),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 125, str(exc)
    return result.returncode, result.stdout


def main() -> int:
    # 1. Feature flag and actual rollback wiring (not just documentation).
    config_path = ROOT / "MAPstore/webfront/apps/erp/src/config.ts"
    layout_path = ROOT / "MAPstore/webfront/apps/erp/src/components/Layout.tsx"
    config = read(config_path)
    layout = read(layout_path)
    flag = re.search(
        r'export const ERP_PHASE4D_WORKSPACE_ENABLED\s*=\s*'
        r'import\.meta\.env\.VITE_ERP_PHASE4D_WORKSPACE\s*!==\s*"0"\s*;',
        config,
    )
    check(
        "feature_flag_is_explicit",
        flag is not None,
        "ERP flag must be disabled exactly by VITE_ERP_PHASE4D_WORKSPACE=0",
    )
    check(
        "feature_flag_has_real_rollback_branch",
        bool(flag) and "ERP_PHASE4D_WORKSPACE_ENABLED ?" in layout
        and "legacySection" in layout,
        "Layout must select the legacy grouping when the flag is off",
    )
    check(
        "rollback_docs_are_scoped",
        "旧技术路由、权限和页面保持可用" in read(ROOT / "docs/phase4/batch4D-plan.md")
        and "回滚" in read(ROOT / "docs/phase4/batch4G-erp-pda.md"),
        "phase 4D/4G plans describe reversible shell rollback",
    )

    # 2. Compose and migration graph are checked by parsers/checkers, not grep.
    compose_code, _ = run(["docker", "compose", "config", "--quiet"])
    check("compose_config_parses", compose_code == 0, "docker compose config --quiet")

    alembic_command = [PYTHON, "backend/scripts/check_alembic_revisions.py"]
    migration_code, migration_output = run(alembic_command)
    single_head = migration_code == 0 and bool(
        re.search(r"单一 head:\s*[^（(]+[（(]共\s*[0-9]+\s*个迁移", migration_output)
    ) and "无重复、单一 head" in migration_output
    check(
        "alembic_single_head_chain",
        single_head,
        "backend/scripts/check_alembic_revisions.py must prove one parsed head and no duplicate revisions",
    )

    # 3. Real local security/reliability/amount test entrypoints.
    test_nodes = [
        "integration/legacy/backend_tests/test_mapstore_boundary.py::test_erp_navigation_separates_traditional_commerce_from_extensions",
        "integration/legacy/backend_tests/test_erp_api.py::test_erp_requires_auth",
        "integration/legacy/backend_tests/test_erp_api.py::test_erp_member_cannot_mutate_inventory",
        "integration/legacy/backend_tests/test_erp_api.py::test_erp_fulfillment_batch_and_ship",
        "integration/legacy/backend_tests/test_erp_reliability.py::test_outbox_enqueue_is_idempotent",
        "integration/legacy/backend_tests/test_erp_reliability.py::test_oversell_rejected_no_movement",
        "integration/legacy/backend_tests/test_erp_reliability.py::test_ship_rolls_back_on_failure",
        "integration/legacy/backend_tests/test_payment_channels.py::test_create_encrypts_and_never_echoes_plaintext",
        "integration/legacy/backend_tests/test_payment_channels.py::test_missing_master_key_refuses_secret_not_degrades",
        "integration/legacy/backend_tests/test_payment_routing.py::test_named_provider_loads_db_secret_not_env",
        "integration/legacy/backend_tests/test_platform_commerce_contract.py::test_facade_has_every_legacy_commerce_url",
    ]
    test_command = [PYTEST, "-q", "--no-cov", *test_nodes]
    test_code, _test_output = run(test_command, timeout=240)
    # pytest's configured plugins may suppress the numeric summary under -q;
    # the process exit code is the authoritative result.  A non-zero exit or
    # timeout remains a hard failure, and no output keyword is treated as proof.
    test_passed = test_code == 0
    check(
        "security_tenant_idempotency_amount_tests",
        test_passed,
        "selected auth/tenant, inventory, fulfillment, idempotency, rollback, secret and payment tests",
    )

    # 4. Static artifact integrity: parse the actual HTML references and verify
    # every referenced file is present and non-empty.  No URL or content claim
    # is inferred from a filename alone.
    erp_index = ROOT / "MAPstore/static/erp/index.html"
    html = read(erp_index)
    refs = re.findall(r'(?:src|href)="([^"?]+)"', html)
    asset_refs = [ref for ref in refs if ref.startswith("/erp/assets/")]
    assets_ok = bool(asset_refs) and all(
        (ROOT / "MAPstore/static" / ref.lstrip("/")).is_file()
        and (ROOT / "MAPstore/static" / ref.lstrip("/")).stat().st_size > 0
        for ref in asset_refs
    )
    check(
        "erp_static_references_resolve",
        assets_ok,
        f"parsed {len(asset_refs)} ERP asset references; each must exist and be non-empty",
    )

    # 5. Health and alerting wiring.  YAML is parsed so service names and probe
    # objects cannot pass merely because a word appears in a comment.
    compose_text = read(ROOT / "docker-compose.yml")
    try:
        import yaml  # type: ignore

        compose = yaml.safe_load(compose_text)
    except Exception:
        compose = None
    services = compose.get("services", {}) if isinstance(compose, dict) else {}
    critical_services = [
        "api", "shop-catalog", "shop-order", "shop-support", "shop-erp",
        "agent", "worker", "scheduler", "event-relay", "audit-writer",
    ]
    missing_health = [
        service for service in critical_services
        if not isinstance(services.get(service), dict) or not services[service].get("healthcheck")
    ]
    check(
        "critical_services_have_healthchecks",
        bool(services) and not missing_health,
        "all critical runtime services need structured compose healthchecks; missing="
        + (",".join(missing_health) or "none"),
    )
    worker_healthcheck = services.get("worker", {}).get("healthcheck", {}) if isinstance(services.get("worker"), dict) else {}
    worker_probe = " ".join(str(item) for item in worker_healthcheck.get("test", []))
    check(
        "worker_healthcheck_uses_task_stream_probe",
        not missing_health and "os.kill(1, 0)" in worker_probe
        and "xinfo_groups" in worker_probe and "xinfo_consumers" in worker_probe
        and "worker-" in worker_probe
        and re.search(r"(?:^|[;\\s\"'])ps(?:$|[;\\s\"'])", worker_probe) is None
        and re.search(r"(?:^|[;\\s\"'])true(?:$|[;\\s\"'])", worker_probe.lower()) is None
        and worker_healthcheck.get("interval") == "15s"
        and worker_healthcheck.get("timeout") == "5s"
        and worker_healthcheck.get("retries") == 6
        and worker_healthcheck.get("start_period") == "20s",
        "worker healthcheck must observe its PID and active Redis Streams consumer with bounded timing",
    )
    app_main = read(ROOT / "backend/app/main.py")
    erp_main = read(ROOT / "MAPstore/services/shop_erp/main.py")
    health_routes = all('@app.get("/' + route + '")' in app_main for route in ("healthz", "readyz"))
    erp_health_routes = all('@app.get("/' + route + '")' in erp_main for route in ("healthz", "readyz"))
    check("api_health_routes_are_declared", health_routes and erp_health_routes, "platform and shop-erp expose healthz/readyz")
    pipeline_health = read(ROOT / "backend/app/platform_services/pipeline_health.py")
    burn_monitor = read(ROOT / "backend/app/platform_services/burn_monitor.py")
    check(
        "internal_health_alert_paths_exist",
        "def pipeline_status" in pipeline_health and "class BurnRateMonitor" in burn_monitor
        and "async def alert" in burn_monitor,
        "pipeline health and burn alert implementations are present",
    )

    # 6. Release gate and backup interfaces must fail closed and be safe to
    # invoke without production credentials.  We intentionally do not provide
    # credentials or a live base URL.
    release_gate = read(ROOT / "backend/scripts/shop_release_gate.sh")
    release_env = os.environ.copy()
    for secret_or_target in (
        "SHOP_BASE_URL", "SHOP_PUBLIC_URL", "STRIPE_SHOP_KEY",
        "STRIPE_SHOP_WEBHOOK_SECRET", "COMMERCE_SMTP_HOST",
        "COMMERCE_SMTP_FROM", "COMMERCE_PLATFORM_ADMIN_EMAILS",
        "COMMERCE_SMTP_USER", "COMMERCE_SMTP_PASSWORD",
    ):
        release_env.pop(secret_or_target, None)
    release_code, release_output = run(
        ["bash", "backend/scripts/shop_release_gate.sh"],
        timeout=30,
        env_vars=release_env,
    )
    release_fails_closed = release_code != 0 and "SHOP_BASE_URL is required" in release_output
    check(
        "release_gate_requires_live_target",
        "require_value SHOP_BASE_URL" in release_gate and release_fails_closed,
        "shop_release_gate.sh rejects a run with no live target instead of skipping smoke checks",
    )
    backup = ROOT / "backend/scripts/shop_backup.sh"
    restore = ROOT / "backend/scripts/shop_restore_drill.sh"
    backup_text = read(backup)
    restore_text = read(restore)
    backup_contract = (
        backup.is_file() and "pg_dump --format=custom" in backup_text
        and "sha256sum" in backup_text and "chmod 600" in backup_text
    )
    restore_contract = (
        restore.is_file() and "sha256sum --check" in restore_text
        and "pg_restore --clean --if-exists" in restore_text
        and "scratch database URL must contain" in restore_text
    )
    check("backup_restore_contracts_are_fail_closed", backup_contract and restore_contract, "backup checksum and scratch-only restore contracts are present")
    backup_code, _ = run(["bash", str(backup)])
    restore_code, _ = run(["bash", str(restore)])
    check("backup_restore_require_explicit_arguments", backup_code == 2 and restore_code == 2, "both scripts reject missing arguments without touching a database")

    # 7. Explicit production evidence.  These are intentionally blocked in a
    # local audit; passing a repository keyword must never imply live proof.
    check("production_entrypoint_smoke", False, "NOT VERIFIED: no authorized production URL/session was supplied")
    check("secrets_and_provider_payment_smoke", False, "NOT VERIFIED: no production secrets, provider or payment credentials supplied")
    check("backup_restore_drill_evidence", False, "NOT VERIFIED: no real PG/object-store backup artifact and disposable restore target supplied")
    check("canary_and_rollback_observation", False, "NOT VERIFIED: manifests provide rolling deployment, not an observed production canary/rollback window")
    check("load_and_rto_rpo_evidence", False, "NOT VERIFIED: no authorized production-like load, failure injection or measured RTO/RPO run")
    check("external_alert_delivery", False, "NOT VERIFIED: no Prometheus/Grafana/alert destination delivery evidence")

    print(f"\nPhase 4H audit: {len(passed)} local checks passed; {len(blocked)} checks blocked")
    if blocked:
        print("Fail-closed verdict: BLOCKED (production release is not approved).")
        return 1
    print("Fail-closed verdict: PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
