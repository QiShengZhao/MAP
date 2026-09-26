"""Read-only audit of app-owned Docker COPY inputs and deployment references."""

import argparse
import json
import re
import shlex
from pathlib import Path


SHOP_DEPENDENCY = re.compile(
    r"(?:\bthor/Dockerfile|\bthor\.platform\.main\b|"
    r"\bapi\.thor\.svc\b|\bthor_platform\b)"
)
THOR_DEPENDENCY = re.compile(r"(?:\bMAPstore[/.]|\./MAPstore)")


def _instructions(path):
    text = path.read_text(encoding="utf-8")
    pending = ""
    start_line = 0
    for line_number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not pending:
            if not line.upper().startswith("COPY "):
                continue
            start_line = line_number
        pending += " " + line.rstrip("\\").strip()
        if raw.rstrip().endswith("\\"):
            continue
        yield start_line, pending.strip()
        pending = ""


def _copy_sources(instruction):
    operation, _, remainder = instruction.partition(" ")
    if operation.upper() != "COPY":
        return ()
    remainder = remainder.strip()
    while remainder.startswith("--"):
        flag, _, remainder = remainder.partition(" ")
        remainder = remainder.lstrip()
        if flag == "--from":
            return ()
        if flag.startswith("--from="):
            return ()
    if remainder.startswith("["):
        try:
            args = json.loads(remainder)
        except json.JSONDecodeError:
            return ()
        if not isinstance(args, list) or not all(isinstance(arg, str) for arg in args):
            return ()
    else:
        args = shlex.split(remainder)
    if len(args) < 2:
        return ()
    return args[:-1]


def scan_repository(root):
    root = Path(root)
    violations = []
    forbidden = {
        "thor": {"MAPstore", "thor_platform"},
        "MAPstore": {"thor", "thor_platform"},
    }
    for owner, blocked in forbidden.items():
        for path in (root / owner).rglob("Dockerfile*"):
            if not path.is_file():
                continue
            relative = path.relative_to(root).as_posix()
            for line, instruction in _instructions(path):
                for source in _copy_sources(instruction):
                    normalized = source.removeprefix("./")
                    first = normalized.split("/", 1)[0]
                    rule = (
                        "docker-broad-source" if normalized in {".", ".."}
                        else "docker-cross-source" if first in blocked else None
                    )
                    if rule:
                        violations.append({
                            "file": relative, "line": line,
                            "rule": rule, "source": source,
                        })
    deployment_files = {
        "MAPstore": [root / "docker-compose.shop.yml"],
        "thor": [root / "docker-compose.thor.yml"],
    }
    for owner in deployment_files:
        deploy_dir = root / owner / "deploy"
        deployment_files[owner].extend(
            path for path in deploy_dir.rglob("*")
            if path.suffix in {".yaml", ".yml"}
        )
    for owner, paths in deployment_files.items():
        matcher = SHOP_DEPENDENCY if owner == "MAPstore" else THOR_DEPENDENCY
        for path in paths:
            if not path.is_file():
                continue
            relative = path.relative_to(root).as_posix()
            for line_number, line in enumerate(
                path.read_text(encoding="utf-8").splitlines(), 1,
            ):
                if line.lstrip().startswith("#"):
                    continue
                match = matcher.search(line)
                if match:
                    violations.append({
                        "file": relative, "line": line_number,
                        "rule": "deployment-cross-reference",
                        "source": match.group(0),
                    })
    return sorted(violations, key=lambda row: (
        row["file"], row["line"], row["rule"], row["source"],
    ))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--strict", action="store_true")
    args = parser.parse_args()
    violations = scan_repository(args.root)
    print(json.dumps({"violation_count": len(violations), "violations": violations}))
    return 1 if args.strict and violations else 0


if __name__ == "__main__":
    raise SystemExit(main())
