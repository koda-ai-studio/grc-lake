"""Contracts for dependency auditing in CI."""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_python_dependency_audit_exports_every_installed_extra() -> None:
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")

    assert "uv sync --frozen --all-extras" in workflow
    assert "uv export --all-extras --no-emit-project" in workflow


def test_dashboard_smoke_asserts_embedded_assessment_data() -> None:
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")

    assert """grep -q 'id="app-data"'""" in workflow
    assert "Executive trust overview" not in workflow


def test_smoke_gate_rejects_failed_cancelled_or_skipped_dependencies() -> None:
    import itertools
    import os
    import subprocess

    import yaml

    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    gate = jobs["smoke"]
    assert gate["if"] == "always()"
    assert set(gate["needs"]) == {
        "pipeline-smoke",
        "python-tests",
        "pre-commit",
        "security",
        "e2e",
        "postgres-migrations",
    }
    step = gate["steps"][0]
    assert step["env"] == {
        "PIPELINE_RESULT": "${{ needs.pipeline-smoke.result }}",
        "TEST_RESULT": "${{ needs.python-tests.result }}",
        "HOOK_RESULT": "${{ needs.pre-commit.result }}",
        "SECURITY_RESULT": "${{ needs.security.result }}",
        "E2E_RESULT": "${{ needs.e2e.result }}",
        "POSTGRES_RESULT": "${{ needs.postgres-migrations.result }}",
    }
    for results in itertools.product(("success", "failure", "cancelled", "skipped"), repeat=len(step["env"])):
        result = subprocess.run(
            ["bash", "-c", step["run"]],
            env={**os.environ, **dict(zip(step["env"], results, strict=True))},
            check=False,
        )
        assert (result.returncode == 0) == all(value == "success" for value in results)


def test_python_matrix_runs_complete_suite_once_and_preserves_artifact_dependencies() -> None:
    import yaml

    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    tests = jobs["python-tests"]
    shards = tests["strategy"]["matrix"]["shard"]
    assert shards == list(range(1, len(shards) + 1))
    assert len(shards) > 1
    assert tests["strategy"]["fail-fast"] is False
    test_step = next(step for step in tests["steps"] if "--ci-shard" in step.get("run", ""))
    assert test_step["env"]["SHARD"] == "${{ matrix.shard }}/${{ strategy.job-total }}"
    assert '-p tools.pytest_shard --ci-shard="$SHARD"' in test_step["run"]
    # Shards balance by recorded module time; the durations file must exist and cover the suite.
    assert "--ci-shard-durations=tools/ci_test_durations.json" in test_step["run"]
    durations = json.loads((ROOT / "tools/ci_test_durations.json").read_text())
    assert len(durations) > 100 and all(name.startswith("tests/") for name in durations)
    assert "-p tools.pytest_strict_imports --allow-import-skip=moto " in test_step["run"]
    assert any("--all-extras" in step.get("run", "") for step in tests["steps"])
    assert "needs" not in tests
    assert not any(step.get("with", {}).get("name") == "web-dist" for step in tests["steps"])
    for name in ("pipeline-smoke", "wheel-smoke", "e2e"):
        assert jobs[name]["needs"] == "web"
        assert any(step.get("with", {}).get("name") == "web-dist" for step in jobs[name]["steps"])
    for name in ("security", "docker-build"):
        assert "needs" not in jobs[name]
    wheel = jobs["wheel-smoke"]
    assert wheel["strategy"]["matrix"]["python"] == ["3.11", "3.13", "3.14"]
    commands = "\n".join(step.get("run", "") for step in wheel["steps"])
    assert "python tools/verify_wheel.py dist/*.whl" in commands
    assert '"$install_root/core/bin/python" "$core_smoke" "$install_root/core"' in commands
    assert not any("pytest" in step.get("run", "") for step in jobs["pipeline-smoke"]["steps"])


def test_python_shards_leave_runtime_headroom_for_collection_and_runner_overhead() -> None:
    import yaml
    from tools.pytest_shard import assign_shards

    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    count = len(jobs["python-tests"]["strategy"]["matrix"]["shard"])
    weights = json.loads((ROOT / "tools/ci_test_durations.json").read_text())
    owners = assign_shards(weights, count)
    loads = [sum(seconds for name, seconds in weights.items() if owners[name] == index) for index in range(count)]
    # A planning budget over recorded case times, not a wall-clock guarantee.
    assert 0 < min(loads) <= max(loads) <= 250, loads


def test_consolidated_copy_artifact_hook_preserves_filename_coverage() -> None:
    import re

    import yaml

    config = yaml.safe_load((ROOT / ".pre-commit-config.yaml").read_text())
    hook = next(hook for repo in config["repos"] for hook in repo["hooks"] if hook["id"] == "no-editor-copy-artifacts")
    for name in ("models 2.py", "catalog 12.json", "Card 3.tsx", "x copy.ts", "x.py.bak", "x.orig"):
        assert re.search(hook["files"], name), name
    for name in ("models.py", "catalog.json", "Card.tsx"):
        assert not re.search(hook["files"], name), name


def test_console_e2e_runs_as_independent_playwright_shards() -> None:
    import yaml

    job = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]["e2e"]
    shards = job["strategy"]["matrix"]["shard"]
    assert shards == list(range(1, len(shards) + 1)) and len(shards) > 1
    assert job["strategy"]["fail-fast"] is False
    install = next(step for step in job["steps"] if step.get("name") == "Install Playwright Chromium")
    assert "--with-deps --only-shell" in install["run"]
    assert "channel: undefined" in (ROOT / "app/web/playwright.config.ts").read_text()
    step = next(step for step in job["steps"] if "run_e2e_console.sh" in step.get("run", ""))
    assert step["env"]["E2E_SHARD"] == "${{ matrix.shard }}/${{ strategy.job-total }}"
    # Each shard starts its own server and lake, so no state is shared between runners.
    script = (ROOT / "tools/run_e2e_console.sh").read_text()
    assert 'tools.run_e2e_shard --shard "$E2E_SHARD"' in script
    receipt = next(s for s in job["steps"] if s.get("name") == "Retain browser plan and timings")
    assert receipt["if"] == "always()"
    assert receipt["with"]["path"] == "build/e2e-shard-${{ matrix.shard }}/"


def test_postgres_recovery_uses_matching_client_major() -> None:
    import yaml

    job = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]["postgres-migrations"]
    assert job["runs-on"] == "ubuntu-24.04"
    major = job["services"]["postgres"]["image"].split(":")[1].split("-")[0]
    steps = job["steps"]
    recovery = next(i for i, step in enumerate(steps) if "tests/test_distributed_" in step.get("run", ""))
    setup = "\n".join(step.get("run", "") for step in steps[:recovery])
    assert f"postgresql-client-{major}" in setup
    assert f"if [[ ! -x /usr/lib/postgresql/{major}/bin/pg_dump" in setup
    assert f'/usr/lib/postgresql/{major}/bin" >> "$GITHUB_PATH"' in setup


def test_ci_uv_version_matches_digest_pinned_container() -> None:
    import re

    import yaml

    version = re.search(r"FROM ghcr.io/astral-sh/uv:([^@]+)@", (ROOT / "Dockerfile").read_text())[1]
    for workflow in (ROOT / ".github/workflows").glob("*.yml"):
        for job in yaml.safe_load(workflow.read_text()).get("jobs", {}).values():
            for step in job.get("steps", []):
                if step.get("uses", "").startswith("astral-sh/setup-uv@"):
                    assert step["with"]["version"] == version, workflow.name


def test_browser_plan_has_headroom_for_build_and_install() -> None:
    import yaml
    from tools.pytest_shard import assign_shards

    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    count = len(jobs["e2e"]["strategy"]["matrix"]["shard"])
    weights = json.loads((ROOT / "tools/ci_e2e_durations.json").read_text())
    owners = assign_shards(weights, count)
    assert max(sum(weights[name] for name in owners if owners[name] == shard) for shard in set(owners.values())) < 190


def test_only_main_exports_shared_build_cache() -> None:
    import yaml

    job = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]["docker-build"]
    build = next(step["with"] for step in job["steps"] if step.get("name") == "Build image (no push)")
    assert build["cache-from"] == "type=gha"
    assert build["cache-to"] == "${{ github.ref == 'refs/heads/main' && 'type=gha,mode=max' || '' }}"


def test_pull_requests_verify_the_demo_site_without_publishing_it() -> None:
    import yaml

    workflow = yaml.safe_load((ROOT / ".github/workflows/pages.yml").read_text(encoding="utf-8"))
    triggers = workflow[True]
    assert "pull_request" in triggers
    assert "pull_request_target" not in triggers
    assert triggers["push"] == {"branches": ["main"]}

    build = workflow["jobs"]["build"]
    assert "if" not in build
    steps = {step.get("name"): step for step in build["steps"]}
    assert "if" not in steps["Click through the demo as Pages serves it"]
    assert steps["Upload Pages artifact"]["if"] == "github.event_name != 'pull_request'"

    assert workflow["permissions"] == {"contents": "read"}
    assert "permissions" not in build
    deploy = workflow["jobs"]["deploy"]["if"]
    assert deploy.startswith("github.event_name != 'pull_request' && (")

    concurrency = workflow["concurrency"]
    assert "github.event.pull_request.number" in concurrency["group"]
    assert concurrency["cancel-in-progress"] == "${{ github.event_name == 'pull_request' }}"
