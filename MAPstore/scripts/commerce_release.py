"""Versioned, owner-isolated Commerce release followed by grants/security gates.

Unversioned databases must complete explicit commerce_adopt first. Metadata
bootstrap is never allowed to mask a missing Alembic history in this pipeline.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys


ADMIN_URLS = {owner: f"{owner.upper()}_DATABASE_ADMIN_URL"
              for owner in ("catalog", "support", "order", "erp")}
FOREIGN_URLS = frozenset({"DATABASE_URL", "DATABASE_ADMIN_URL", "AGENT_CONTROL_DATABASE_URL",
    "AGENT_CONTROL_DATABASE_ADMIN_URL", "THOR_PLATFORM_DATABASE_URL", "THOR_PLATFORM_DATABASE_ADMIN_URL",
    "COMMERCE_IDENTITY_DATABASE_URL", "COMMERCE_IDENTITY_DATABASE_ADMIN_URL",
    *(f"{owner.upper()}_DATABASE_URL" for owner in ADMIN_URLS)})


def release_commands(owners: tuple[str, ...], environ: dict) -> list[tuple[list[str], dict]]:
    """Each migration child receives exactly one owner admin URL."""
    if not owners or len(owners) != len(set(owners)) or set(owners) - ADMIN_URLS.keys():
        raise ValueError("explicit distinct Commerce release owners required")
    if any(environ.get(key, "").strip() for key in FOREIGN_URLS):
        raise ValueError("release process must not receive foreign or runtime database URLs")
    if any(environ.get(key, "").strip() for owner, key in ADMIN_URLS.items() if owner not in owners):
        raise ValueError("release process has an unselected owner credential")
    if any(not environ.get(ADMIN_URLS[owner], "").strip() for owner in owners):
        raise ValueError("selected Commerce admin URL missing")
    if environ.get("DB_ALLOW_SHARED_FALLBACK", "false").lower() not in {"false", "0", "no", "off", ""}:
        raise ValueError("DB_ALLOW_SHARED_FALLBACK must be false")
    commands = []
    for owner in owners:
        env = {key: value for key, value in environ.items() if key not in ADMIN_URLS.values()}
        env[ADMIN_URLS[owner]] = environ[ADMIN_URLS[owner]]
        env["COMMERCE_MIGRATION_DOMAIN"] = owner
        commands.append(([sys.executable, "-m", "MAPstore.scripts.commerce_migrate", owner, "upgrade"], env))
    # The existing hardening runners touch only their explicit owner tables.
    groups = (({"catalog", "support"}, "MAPstore.scripts.catalog_support_schema_release"),
              ({"order", "erp"}, "MAPstore.scripts.commerce_schema_release"))
    for group, module in groups:
        selected = set(owners) & group
        if not selected:
            continue
        if selected != group:
            raise ValueError("release hardening requires catalog+support or order+erp pairs")
        env = {key: value for key, value in environ.items() if key not in ADMIN_URLS.values()}
        env.update({ADMIN_URLS[owner]: environ[ADMIN_URLS[owner]] for owner in selected})
        commands.append(([sys.executable, "-m", module, "apply-and-verify"], env))
    return commands


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["apply-and-verify"])
    parser.add_argument("--owners", nargs="+", choices=tuple(ADMIN_URLS), required=True)
    args = parser.parse_args(argv)
    try:
        commands = release_commands(tuple(args.owners), dict(os.environ))
        for command, env in commands:
            subprocess.run(command, env=env, check=True)
        return 0
    except (ValueError, subprocess.CalledProcessError) as exc:
        # Command arguments contain no connection URLs or credentials.
        print(f"Commerce versioned release blocked: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
