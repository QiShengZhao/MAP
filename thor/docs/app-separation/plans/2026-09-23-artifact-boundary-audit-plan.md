# Application Artifact Boundary Audit Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Report and strictly block cross-application Docker source copies and application-specific deployment references without changing deployment behavior.

**Architecture:** A read-only repository QA script scans application Dockerfiles' `COPY` source operands and app-specific Compose/K8s text. It emits stable JSON records and has an optional nonzero strict mode. This complements but does not replace the AST audit or post-build image inspection.

**Tech Stack:** Python 3.12 standard library, pytest 9.

---

### Task 1: Docker COPY source boundary

**Files:** Create `scripts/check_application_artifacts.py`; create `tests/test_application_artifacts.py`; modify `README.md`.

- [ ] **Red test:** Create a temporary repo with `thor/Dockerfile` containing `COPY MAPstore MAPstore` and `COPY thor thor`, `MAPstore/services/Dockerfile` containing `COPY thor_platform/db.py /srv/core/db.py` and `COPY MAPstore MAPstore`, and `thor/Dockerfile.platform` containing `COPY . .`. Assert the scanner returns exactly three violations in stable file/line order; local-owner copies remain allowed.

```python
def test_docker_copy_sources_are_owner_scoped(tmp_path):
    write(tmp_path, "thor/Dockerfile", "COPY MAPstore MAPstore\nCOPY thor thor\n")
    write(tmp_path, "thor/Dockerfile.platform", "COPY . .\n")
    write(tmp_path, "MAPstore/services/Dockerfile", "COPY thor_platform/db.py /srv/core/db.py\nCOPY MAPstore MAPstore\n")
    assert [(v["file"], v["line"], v["rule"]) for v in scan_repository(tmp_path)] == [
        ("MAPstore/services/Dockerfile", 1, "docker-cross-source"),
        ("thor/Dockerfile", 1, "docker-cross-source"),
        ("thor/Dockerfile.platform", 1, "docker-broad-source"),
    ]
```

- [ ] **Verify red:** `.venv/bin/python -m pytest -q tests/test_application_artifacts.py -k docker_copy`; expect an assertion that the scanner is absent.
- [ ] **Green implementation:** Iterate `root/"thor"` and `root/"MAPstore"` with `rglob("Dockerfile*")`; for each `COPY` line use `shlex.split`, ignore `--from=...` stage copies, treat all operands except the last as sources. A `.` source is broad; source first path segment `MAPstore` under Thor or `thor`/`thor_platform` under Commerce is cross-source. Record `{file,line,rule,source}` and sort `(file,line,rule,source)`.
- [ ] **Verify green:** Run the test. Add a read-only JSON CLI with `--root` and `--strict` matching the import audit's return semantics.

### Task 2: App-specific deployment references

**Files:** Modify `scripts/check_application_artifacts.py`, `tests/test_application_artifacts.py`, `README.md`.

- [ ] **Red test:** In the same temporary repo add `docker-compose.shop.yml` with `dockerfile: thor/Dockerfile.platform`, `docker-compose.thor.yml` with `./MAPstore/static`, and `MAPstore/deploy/k8s-shop.yaml` with `api.thor.svc.cluster.local`. Assert three `deployment-cross-reference` violations in stable order and strict CLI exit 1 with JSON count 6 for the combined fixture.

```python
write(tmp_path, "docker-compose.shop.yml", "dockerfile: thor/Dockerfile.platform\n")
write(tmp_path, "docker-compose.thor.yml", "- ./MAPstore/static:/srv/static:ro\n")
write(tmp_path, "MAPstore/deploy/k8s-shop.yaml", "proxy_pass http://api.thor.svc.cluster.local:80;\n")
assert sum(v["rule"] == "deployment-cross-reference" for v in scan_repository(tmp_path)) == 3
```

- [ ] **Verify red:** Run the deployment test and observe the missing records.
- [ ] **Green implementation:** Scan only `docker-compose.shop.yml`, `docker-compose.thor.yml`, `MAPstore/deploy/*.yaml`, and `thor/deploy/*.yaml`. For Shop files match `thor/Dockerfile`, `thor.platform.main`, `api.thor.svc`, or `thor_platform`; for Thor files match `MAPstore/`, `MAPstore.` or `./MAPstore`. Emit one record per matching line, no mutation.
- [ ] **Verify green and baseline:** Run both unit tests; run the CLI against root without strict to count, then with `--strict` and record expected nonzero in `thor/docs/app-separation/progress.md`. Update root `README.md` to state that Docker COPY plus app-specific deployment text are audited, but built image contents and runtime service independence remain unverified.
