"""Fail-closed paths, owner images and release ordering in the split CI."""
from pathlib import Path
import copy
import json
import re
import os
import shlex
import subprocess
import sys

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[1]
CI = ROOT / ".github/workflows/ci.yml"
IMAGES = {
    "thor", "thor-agent", "shop-catalog", "shop-order", "shop-support",
    "shop-erp", "shop-identity", "shop-gateway", "shop-catalog-support-schema",
}


def workflow():
    return yaml.safe_load(CI.read_text())


def steps(job):
    return "\n".join(str(step.get("run", "")) for step in job.get("steps", []))


def frontend_invocations(job, directory):
    """Recognize the deliberately simple npm-only frontend release steps.

    Do not interpret arbitrary shell programs: control flow, here-doc bodies,
    echoed text, conditional steps and wrong-owner directories cannot prove a
    required gate executed. Complex scripts need their own executable contract.
    """
    invocations = []
    for step_index, step in enumerate(job.get("steps", [])):
        if step.get("working-directory") != directory or step.get("if") or step.get("continue-on-error"):
            continue
        parsed = []
        for line in str(step.get("run", "")).splitlines():
            try:
                command = shlex.split(line, comments=True)
            except ValueError:
                parsed = []
                break
            if not command:
                continue
            if (len(command) == 3 and command[:2] == ["npm", "run"]
                    and re.fullmatch(r"[\w:-]+", command[2])):
                parsed.append(command[2])
            elif command != ["npm", "ci", "--ignore-scripts"]:
                parsed = []
                break
        invocations.extend(((step_index, line_index), script)
                           for line_index, script in enumerate(parsed))
    return invocations


def assert_frontend_boundary_before_build(job, directory, builds):
    commands = frontend_invocations(job, directory)
    boundary = [position for position, script in commands if script == "test:boundary"]
    assert len(boundary) == 1, f"{directory} needs one unconditional executable owner boundary gate"
    for build in builds:
        positions = [position for position, script in commands if script == build]
        assert positions, f"{directory} does not execute {build}"
        assert all(boundary[0] < position for position in positions), (
            f"{directory} boundary gate must execute before {build}")


def test_ci_has_no_removed_monolith_paths_or_namespace():
    source = CI.read_text()
    assert not re.search(r"(?<![\w/])backend/(?:requirements|tests|scripts|deploy|app)", source)
    assert "agent-platform" not in source
    assert "^agent/engine/" not in source
    assert "^backend/app/packs/" not in source


def test_owner_unit_tests_keep_coverage_gate_on_real_paths():
    job = workflow()["jobs"]["test"]
    cases = job.get("strategy", {}).get("matrix", {}).get("include", [])
    assert {case["tests"] for case in cases} == {"thor/tests", "MAPstore/tests"}
    for case in cases:
        assert (ROOT / case["requirements"]).is_file()
        assert (ROOT / case["tests"]).is_dir()
    command = steps(job)
    assert "--cov-fail-under=40" in command
    assert "--cov=${{ matrix.coverage }}" in command


def test_artifact_job_runs_authoritative_owner_coverage_policy():
    job = workflow()["jobs"]["artifacts"]
    commands = [step["run"] for step in job["steps"]
                if "python -m pytest" in step.get("run", "")]
    assert len(commands) == 1
    assert "tests/test_application_coverage_policy.py" in shlex.split(commands[0]), (
        "artifacts must execute the source-only coverage policy contract")


def test_artifact_job_installs_thor_fixture_dependency():
    # Importing thor.tests also imports the sandbox through thor.__init__.
    requirements = (ROOT / "thor/requirements-platform.txt").read_text().splitlines()
    pin, = (line for line in requirements if line.startswith("kubernetes-asyncio=="))
    for step in workflow()["jobs"]["artifacts"]["steps"]:
        command = shlex.split(step.get("run", ""), comments=True)
        if command[:3] == ["python", "-m", "pytest"]:
            break
        if (command[:4] == ["python", "-m", "pip", "install"] and pin in command
                and not step.get("if") and not step.get("continue-on-error")):
            return
    pytest.fail(f"artifacts must install {pin} before collecting Thor fixtures")


def test_owner_job_prepares_real_native_pg_and_required_docker_policy_image():
    job = workflow()["jobs"]["test"]
    assert job["runs-on"] == "ubuntu-24.04"
    assert job.get("env", {}).get("APP_TEST_PG_BIN") == "/usr/lib/postgresql/16/bin"
    assert job.get("env", {}).get("COMMERCE_TEST_POSTGRES_IMAGE") == "postgres:16"
    install = next((step for step in job["steps"]
                    if "postgresql-16" in step.get("run", "")), None)
    assert install, "owner tests require real native PG16, not a macOS path or skips"
    assert "postgresql-client-16" in install["run"]
    assert "docker pull postgres:16" in install["run"]
    assert "docker info" in install["run"]
    assert "install -d -m 1777 /private/tmp" in install["run"]
    assert all(binary in install["run"] for binary in (
        "initdb", "pg_ctl", "createdb", "psql", "pg_dump", "pg_restore"))
    assert '"$APP_TEST_PG_BIN/' in install["run"]
    assert job["steps"].index(install) < next(
        index for index, step in enumerate(job["steps"]) if "pytest" in step.get("run", ""))


def test_commerce_owner_job_installs_runtime_test_driver_and_multipart_contract():
    job = workflow()["jobs"]["test"]
    commerce = next(case for case in job["strategy"]["matrix"]["include"]
                    if case["coverage"] == "MAPstore")
    assert "python-multipart==0.0.12" in commerce.get("test_dependencies", "")
    assert "psycopg2-binary==2.9.10" in commerce.get("test_dependencies", "")
    install = next(step for step in job["steps"]
                   if step.get("name") == "Install owner runtime and test tooling")
    assert install["env"].get("OWNER_TEST_DEPENDENCIES") == "${{ matrix.test_dependencies }}"
    assert "$OWNER_TEST_DEPENDENCIES" in install["run"]


def test_owner_test_install_does_not_override_thor_pinned_alembic():
    job = workflow()["jobs"]["test"]
    cases = {case["coverage"]: case for case in job["strategy"]["matrix"]["include"]}
    assert cases["thor"].get("migration_dependency", "") == ""
    assert cases["MAPstore"].get("migration_dependency") == "alembic==1.13.2"
    common = next(step for step in job["steps"] if step.get("name") == "Install owner runtime and test tooling")
    assert "alembic==1.13.2" not in common["run"]
    assert common["env"]["MIGRATION_DEPENDENCY"] == "${{ matrix.migration_dependency }}"


def test_real_postgres_rls_and_native_http_remain_publish_gates():
    jobs = workflow()["jobs"]
    assert "thor/scripts/init_db.py" in steps(jobs["postgres-security"])
    assert "thor/scripts/check_rls.py" in steps(jobs["postgres-security"])
    assert "thor/deploy/postgres-init.sql" in steps(jobs["postgres-security"])
    native = jobs.get("native-http", {})
    assert native.get("runs-on") == "macos-15"
    assert "tests/test_hard_split_real_services.py" in steps(native)
    assert "tests/test_registered_signal_real_http.py" in steps(native)
    assert "postgresql@15" in steps(native) and "redis" in steps(native)


def test_native_http_keeps_real_browser_and_fresh_frontend_dependencies():
    job = workflow()["jobs"]["native-http"]
    assert "frontend" in job.get("needs", [])
    node = next((step for step in job["steps"]
                 if step.get("uses", "").startswith("actions/setup-node@")), None)
    assert node and int(node["with"]["node-version"]) >= 22
    install = next((step for step in job["steps"]
                    if "npm ci" in step.get("run", "")), None)
    assert install and install["working-directory"] == "MAPstore/webfront"
    assert "playwright install chrome" in steps(job)
    downloads = [step["with"]["name"] for step in job["steps"]
                 if step.get("uses", "").startswith("actions/download-artifact@")]
    assert set(downloads) == {"commerce-static", "thor-platform-static"}
    assert "rsync --archive --delete" in steps(job)
    assert 'SIX_BLOCK_PG_BIN' in steps(job)
    assert 'brew --prefix postgresql@15' in steps(job)


def test_build_matrix_has_every_owner_and_existing_explicit_dockerfiles():
    job = workflow()["jobs"]["image"]
    cases = job.get("strategy", {}).get("matrix", {}).get("include", [])
    assert {case["image"] for case in cases} == IMAGES
    assert len(cases) == len(IMAGES)
    for case in cases:
        assert (ROOT / case["dockerfile"]).is_file()
        if case["image"] in {"shop-catalog", "shop-order", "shop-support", "shop-erp"}:
            owner = case["image"].replace("-", "_")
            assert case["target"] == owner
            assert case["build_args"] == f"SERVICE={owner}"
    build = next(step for step in job["steps"]
                 if step.get("uses", "").startswith("docker/build-push-action@"))
    assert build["with"]["file"] == "${{ matrix.dockerfile }}"
    assert build["with"]["target"] == "${{ matrix.target }}"
    assert build["with"]["build-args"] == "${{ matrix.build_args }}"
    assert build["with"]["load"] is True
    assert build["with"].get("push", False) is False
    probe = next(step for step in job["steps"] if "docker run" in step.get("run", ""))
    assert probe["env"]["MODULES"] == "${{ matrix.imports }}"
    assert '--network none' in probe["run"]
    assert 'os.environ["MODULES"]' in probe["run"]


def test_frontend_artifacts_feed_image_builds():
    jobs = workflow()["jobs"]
    frontend = jobs.get("frontend", {})
    cases = frontend.get("strategy", {}).get("matrix", {}).get("include", [])
    assert {case["directory"] for case in cases} == {"thor/webfront", "MAPstore/webfront"}
    assert {case["static"] for case in cases} == {"thor/platform/static", "MAPstore/static"}
    assert "npm run build" in steps(frontend)
    assert any(step.get("uses", "").startswith("actions/upload-artifact@")
               for step in frontend.get("steps", []))
    image = jobs["image"]
    assert "frontend" in image.get("needs", [])
    assert any(step.get("uses", "").startswith("actions/download-artifact@")
               for step in image["steps"])


def test_frontend_boundary_behaviors_are_required_before_build_and_publish():
    jobs = workflow()["jobs"]
    assert_frontend_boundary_before_build(jobs["frontend"], "${{ matrix.directory }}", {"build"})
    required = {
        "thor/webfront": {"apps/console/src/authority-boundary.test.cjs"},
        "MAPstore/webfront": {
            "test/vite-test-server.test.mjs",
            "apps/erp/src/commerce-management-boundary.test.cjs",
            "apps/erp/src/commerceAuth.owner.behavior.test.mjs",
            "apps/erp/src/platform-management-api.test.cjs",
            "apps/erp/src/pages/ShopsPage.behavior.test.mjs",
            "apps/erp/src/pages/CommerceFinance.behavior.test.mjs",
            "apps/erp/src/pages/OwnerPagination.behavior.test.mjs",
            "apps/erp/src/pages/PlatformManagementContracts.behavior.test.mjs",
        },
    }
    for directory, tests in required.items():
        package = json.loads((ROOT / directory / "package.json").read_text())
        command = shlex.split(package["scripts"].get("test:boundary", ""))
        assert command[:2] == ["node", "--test"]
        assert tests <= set(command[2:])
        assert all((ROOT / directory / path).is_file() for path in tests)
    frontend_workflow = yaml.safe_load((ROOT / ".github/workflows/webfront.yml").read_text())
    standalone = frontend_workflow["jobs"]["typecheck-and-build"]
    assert_frontend_boundary_before_build(standalone, "thor/webfront", {"build:console"})
    assert_frontend_boundary_before_build(standalone, "MAPstore/webfront", {"build:erp", "build:shopfront"})


@pytest.mark.parametrize("scope", ["matrix", "standalone"])
@pytest.mark.parametrize("mutation", ["comment", "echo", "heredoc", "wrong-directory", "after-build"])
def test_frontend_boundary_gate_rejects_nonexecuting_or_misplaced_commands(monkeypatch, scope, mutation):
    """A quoted or commented command is not evidence of a release gate."""
    document = copy.deepcopy(workflow()) if scope == "matrix" else yaml.safe_load(
        (ROOT / ".github/workflows/webfront.yml").read_text())
    job = document["jobs"]["frontend" if scope == "matrix" else "typecheck-and-build"]
    boundary = next(step for step in job["steps"] if "npm run test:boundary" in step.get("run", ""))
    if mutation in {"comment", "echo", "heredoc"}:
        replacement = {
            "comment": "# npm run test:boundary",
            "echo": 'echo "npm run test:boundary"',
            "heredoc": "cat <<'TEXT'\nnpm run test:boundary\nTEXT",
        }[mutation]
        boundary["run"] = boundary["run"].replace("npm run test:boundary", replacement)
    elif mutation == "wrong-directory":
        boundary["working-directory"] = "integration/legacy"
    elif scope == "matrix":
        boundary["run"] = boundary["run"].replace(
            "npm run test:boundary\n", "") + "\nnpm run test:boundary\n"
    else:
        job["steps"].remove(boundary)
        job["steps"].append(boundary)
    if scope == "matrix":
        monkeypatch.setattr(sys.modules[__name__], "workflow", lambda: document)
    else:
        original = Path.read_text
        monkeypatch.setattr(Path, "read_text", lambda path, *args, **kwargs:
                            yaml.safe_dump(document) if path == ROOT / ".github/workflows/webfront.yml"
                            else original(path, *args, **kwargs))
    with pytest.raises(AssertionError):
        test_frontend_boundary_behaviors_are_required_before_build_and_publish()


def test_frontend_locked_installs_cover_all_matrix_owners():
    job = workflow()["jobs"]["frontend"]
    install = next(step for step in job["steps"] if step.get("name") == "Install owner frontend dependencies")
    assert install["working-directory"] == "${{ matrix.directory }}"
    assert shlex.split(install["run"]) == ["npm", "ci", "--ignore-scripts"]
    setup = next(step for step in job["steps"] if step.get("uses", "").startswith("actions/setup-node@"))
    assert setup["with"]["cache-dependency-path"] == "${{ matrix.directory }}/package-lock.json"
    standalone = yaml.safe_load((ROOT / ".github/workflows/webfront.yml").read_text())["jobs"]["typecheck-and-build"]
    for case in job["strategy"]["matrix"]["include"]:
        owner = ROOT / case["directory"]
        package = json.loads((owner / "package.json").read_text())
        lock = json.loads((owner / "package-lock.json").read_text())
        assert lock["lockfileVersion"] == 3
        assert lock["packages"][""]["workspaces"] == package["workspaces"]
        for name in package["devDependencies"]:
            assert f"node_modules/{name}" in lock["packages"]
        native_packages = {"esbuild": "@esbuild/linux-x64",
                           "rollup": "@rollup/rollup-linux-x64-gnu",
                           "rolldown": "@rolldown/binding-linux-x64-gnu"}
        bundlers = [path for path in lock["packages"] if path.rsplit("/", 1)[-1] in native_packages]
        assert bundlers, "owner lock must include its actual bundler dependency closure"
        for path in bundlers:
            native = path.rsplit("/", 1)[0] + "/" + native_packages[path.rsplit("/", 1)[-1]]
            value = lock["packages"].get(native, {})
            assert value.get("integrity") and value.get("resolved"), (
                f"Ubuntu CI needs complete locked native package {native}")
        install_steps = [step for step in standalone["steps"]
                         if step.get("working-directory") == case["directory"]
                         and step.get("name", "").startswith("Install ")]
        assert len(install_steps) == 1
        assert shlex.split(install_steps[0]["run"]) == ["npm", "ci", "--ignore-scripts"]


def test_real_image_cutover_cli_help_is_required_before_publish():
    job = workflow()["jobs"]["image"]
    cases = {case["image"]: case for case in job["strategy"]["matrix"]["include"]}
    identity_cli = cases["shop-identity"].get("cli_modules", "").split(",")
    carrier_cli = cases["shop-catalog-support-schema"].get("cli_modules", "").split(",")
    assert "MAPstore.identity.migrate" in identity_cli
    assert {"MAPstore.identity.migrate", "MAPstore.scripts.migrate_seller_shops"} <= set(carrier_cli)
    probe = next((step for step in job["steps"] if "CLI_MODULES" in step.get("env", {})), None)
    assert probe and probe["env"]["CLI_MODULES"] == "${{ matrix.cli_modules }}"
    assert "docker run" in probe["run"] and "--network none" in probe["run"]
    assert '--entrypoint python' in probe["run"] and '--help' in probe["run"]


def test_schema_carrier_image_probe_checks_installed_adoption_driver():
    job = workflow()["jobs"]["image"]
    cases = {case["image"]: case for case in job["strategy"]["matrix"]["include"]}
    for image in ("shop-order", "shop-catalog-support-schema"):
        assert "psycopg2" in cases[image]["imports"].split(",")


def test_publish_pushes_tested_images_not_rebuilds_and_keeps_all_gates():
    jobs = workflow()["jobs"]
    publish = jobs["publish"]
    assert set(publish.get("needs", [])) >= {
        "test", "engine-purity", "postgres-security", "native-http", "artifacts", "image",
    }
    assert set(publish["strategy"]["matrix"]["image"]) == IMAGES
    assert not any(step.get("uses", "").startswith("docker/build-push-action@")
                   for step in publish["steps"])
    assert "docker load" in steps(publish) and "docker push" in steps(publish)
    assert "secrets.GITHUB_TOKEN" in str(publish)
    for job in jobs.values():
        assert not job.get("continue-on-error", False)
        assert all(not step.get("continue-on-error", False) for step in job.get("steps", []))
    assert "|| true" not in steps(jobs["deploy"])


def test_flink_native_images_pass_both_checkpoint_tests_before_export():
    job = workflow()["jobs"]["flink"]
    cases = job["strategy"]["matrix"]["include"]
    assert {(c["arch"], c["runner"]) for c in cases} == {
        ("amd64", "ubuntu-24.04"), ("arm64", "ubuntu-24.04-arm"),
    }
    assert job["runs-on"] == "${{ matrix.runner }}"
    assert job.get("permissions", {}).get("packages") != "write"
    checks = []
    for step in job["steps"]:
        if step.get("if"):
            continue
        options = step.get("with", {})
        if step.get("uses", "").startswith("docker/build-push-action@"):
            assert options["file"] == "thor/flink/Dockerfile"
            assert options["platforms"] == "linux/${{ matrix.arch }}"
            assert options["load"] is True and options["push"] is False
            checks.append("build")
        for line in step.get("run", "").replace("\\\n", " ").splitlines():
            if line.strip().startswith("python thor/flink/smoke_test.py"):
                checks.append("s3" if "--minio-image" in shlex.split(line) else "file")
            if "docker save" in line:
                checks.append("save")
        if step.get("uses", "").startswith("actions/upload-artifact@"):
            assert options["name"] == "flink-${{ matrix.arch }}"
            checks.append("upload")
    assert checks == ["build", "file", "s3", "save", "upload"]


def test_flink_publication_reuses_tested_archives_only_after_all_gates():
    jobs = workflow()["jobs"]
    publish = jobs["publish-flink"]
    gates = {"test", "engine-purity", "postgres-security", "native-http", "artifacts", "image", "flink"}
    for job in (jobs["publish"], publish):
        assert gates <= set(job["needs"])
        assert job["if"] == "github.event_name == 'push' && github.ref == 'refs/heads/main'"
    assert publish["permissions"]["packages"] == "write"
    assert any(s.get("uses", "").startswith("actions/download-artifact@")
               and s["with"].get("pattern") == "flink-*" for s in publish["steps"])
    assert not any(s.get("uses", "").startswith("docker/build-push-action@") for s in publish["steps"])
    commands = steps(publish)
    assert not re.search(r"docker (?:buildx )?build\b", commands)
    assert commands.index("docker load") < commands.index("docker push") < commands.index(
        "docker buildx imagetools create") < commands.rindex("docker buildx imagetools inspect")
    assert {"publish", "publish-flink"} <= set(jobs["deploy"]["needs"])


def test_deploy_uses_existing_split_manifests_namespaces_and_secret():
    deploy = workflow()["jobs"]["deploy"]
    cases = deploy.get("strategy", {}).get("matrix", {}).get("include", [])
    assert {(case["namespace"], case["manifest"]) for case in cases} == {
        ("thor", "thor/deploy/k8s.yaml"), ("shop", "MAPstore/deploy/k8s-shop.yaml"),
    }
    for case in cases:
        assert (ROOT / case["manifest"]).is_file()
    assert "vars.DEPLOY_K8S == 'true'" in deploy["if"]
    assert "secrets.KUBE_CONFIG_DATA" in str(deploy)
    release = steps(deploy)
    assert release.index("Wait for owner migrations") < release.index("Roll out owner services")
    assert "job/commerce-identity-schema-release" in release
    assert "job/commerce-catalog-support-schema-release" in release
    assert "job/commerce-schema-release" in release
    assert "/readyz" in release
    assert "*=$IMG" not in release


def test_engine_purity_gate_uses_current_engine_and_full_push_range():
    job = workflow()["jobs"]["engine-purity"]
    purity = steps(job)
    assert "tests/test_split_engine_artifacts.py" in purity
    assert "thor/engine/" in purity
    diff = next(step for step in job["steps"] if "PUSH_BASE" in step.get("env", {}))
    assert diff["env"]["PUSH_BASE"] == "${{ github.event.before }}"
    assert 'BASE="$PUSH_BASE"' in diff["run"]
    assert "[engine-change]" in purity
    assert "base ref" not in purity or "::error::" in purity


def test_workflow_frontend_node_matches_declared_commerce_engine():
    document = yaml.safe_load((ROOT / ".github/workflows/webfront.yml").read_text())
    node = next(step for step in document["jobs"]["typecheck-and-build"]["steps"]
                if step.get("uses", "").startswith("actions/setup-node@"))
    assert int(str(node["with"]["node-version"]).split(".")[0]) >= 22


@pytest.mark.parametrize("namespace,manifest", [
    ("thor", "thor/deploy/k8s.yaml"), ("shop", "MAPstore/deploy/k8s-shop.yaml"),
])
def test_release_renderer_pins_jobs_before_start_and_preserves_owner_grants(tmp_path, namespace, manifest):
    deploy = workflow()["jobs"]["deploy"]
    render = next((step for step in deploy["steps"] if step.get("id") == "render"), None)
    assert render, "release must render immutable image tags before creating Jobs"
    match = re.search(r"<<'PY'\n(.*?)\nPY(?:\n|$)", render["run"], re.S)
    assert match, "renderer must be executable Python, not shell text rewriting"
    env = {**os.environ, "RELEASE_NAMESPACE": namespace, "RELEASE_MANIFEST": manifest,
           "RELEASE_REGISTRY": "ghcr.io/fixture-owner", "GITHUB_SHA": "a" * 40,
           "RUNNER_TEMP": str(tmp_path), "PYTHONDONTWRITEBYTECODE": "1"}
    result = subprocess.run([sys.executable, "-B", "-c", match.group(1)], cwd=ROOT,
                            env=env, text=True, capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr
    original = [doc for doc in yaml.safe_load_all((ROOT / manifest).read_text()) if doc]
    rendered = []
    for filename in ("namespaces.yaml", "migrations.yaml", "services.yaml"):
        rendered.extend(doc for doc in yaml.safe_load_all((tmp_path / filename).read_text()) if doc)
    by_identity = {(doc["kind"], doc["metadata"]["name"]): doc for doc in rendered}
    for before in original:
        after = by_identity[(before["kind"], before["metadata"]["name"])]
        if before["kind"] not in {"Deployment", "Job"}:
            assert after == before
            continue
        original_containers = before["spec"]["template"]["spec"]["containers"]
        actual_containers = after["spec"]["template"]["spec"]["containers"]
        for source, target in zip(original_containers, actual_containers, strict=True):
            assert target["image"].endswith(":" + "a" * 40)
            assert target["image"].startswith("ghcr.io/fixture-owner/")
            assert {k: v for k, v in source.items() if k != "image"} == {
                k: v for k, v in target.items() if k != "image"}
    jobs = [doc["metadata"]["name"] for doc in rendered if doc["kind"] == "Job"]
    assert set(jobs) == ({"commerce-schema-release", "commerce-identity-schema-release",
                         "commerce-catalog-support-schema-release"} if namespace == "shop" else set())


def test_workflow_shell_blocks_parse_without_executing_commands():
    for job_name, job in workflow()["jobs"].items():
        for step in job.get("steps", []):
            if "run" not in step:
                continue
            script = re.sub(r"\$\{\{.*?\}\}", "fixture", step["run"], flags=re.S)
            result = subprocess.run(["bash", "-n"], input=script, text=True,
                                    capture_output=True, timeout=5)
            assert result.returncode == 0, f"{job_name}/{step.get('name')}: {result.stderr}"
