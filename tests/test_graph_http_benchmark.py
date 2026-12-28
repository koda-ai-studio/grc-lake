"""HTTP measurements fail closed and retain authenticated tenant evidence."""

import json
from types import SimpleNamespace

import httpx
import pytest
from tools.benchmark_investigation import attempt


@pytest.mark.parametrize("frozen_catalogs", [False, True])
def test_http_workload_uses_auth_and_preserves_tenant_bindings(tmp_path, monkeypatch, frozen_catalogs):
    from tools.benchmark_investigation_http import run_http_workload

    # A benchmark must never migrate an operator's configured database.
    monkeypatch.setenv("TRUSTOPS_DATABASE_URL", "postgresql://must-not-connect.invalid/private")
    monkeypatch.setenv("GRC_LAKE_ALLOW_INSECURE", "1")
    report = run_http_workload(
        tmp_path, rows=12, tenants=2, concurrency=2, repeats=1, seed=5, frozen_catalogs=frozen_catalogs
    )
    assert report["correctness_ok"]
    assert report["seed"] == 5
    assert all(report["checks"].values())
    assert report["checks"]["unauthenticated_rejected"]
    assert report["checks"]["foreign_root_rejected"]
    # Both tenants request the identical root ID and each gets only its own record.
    assert report["checks"]["account_collision_isolation"]
    assert report["retained_bytes"] > 0
    for scenario in ("balanced", "skewed"):
        burst = report["scenarios"][scenario]
        assert burst["wall_seconds"] > 0
        assert burst["reads_per_second"] == pytest.approx(burst["reads"] / burst["wall_seconds"])
    assert report["checks"]["exact_bindings"]
    assert report["checks"]["stale_version_rejected"]
    for scenario in ("balanced", "skewed"):
        assert report["scenarios"][scenario]["per_tenant"]["tenant-1"]["completed"] == 2
    assert report["scenarios"]["skewed"]["per_tenant"]["tenant-0"]["completed"] == 8
    assert all(r["http_status"] == 200 and r["response_body_bytes"] > 0 for r in report["reads"])
    assert "must-not-connect" not in json.dumps(report)
    assert not list(tmp_path.rglob("credentials*"))


def test_sustained_and_idle_reads_retain_per_tenant_outcomes_and_queue_latency(tmp_path):
    from tools.benchmark_investigation_http import run_http_workload

    report = run_http_workload(
        tmp_path,
        rows=12,
        tenants=2,
        concurrency=2,
        repeats=1,
        frozen_catalogs=True,
        sustained_seconds=0.2,
        idle_seconds=0.01,
    )
    assert report["correctness_ok"]
    assert report["scenarios"]["sustained"]["wall_seconds"] >= 0.2
    for tenant in ("tenant-0", "tenant-1"):
        measured = report["scenarios"]["sustained"]["per_tenant"][tenant]
        assert measured["submitted"] > 0
        assert measured["completed"] == measured["submitted"]
        assert measured["max_success_gap_seconds"] >= 0
        assert measured["latency_including_queue_seconds"]["p95"] >= measured["latency_seconds"]["p95"]
    idle = [r for r in report["reads"] if r["query"] == "after_idle"]
    assert len(idle) == 2
    assert all(r["http_status"] == 200 for r in idle)
    assert report["cache"]["max_bytes"] == 128 * 1024 * 1024
    assert report["cache"]["retained_bytes"] >= 0


@pytest.fixture
def slow_app():
    import time

    from fastapi import FastAPI

    app = FastAPI()

    @app.get("/slow")
    def slow():
        time.sleep(2)
        return {}

    return app


def test_busy_server_shutdown_does_not_mask_the_request_failure(slow_app):
    from tools.benchmark_investigation_http import loopback_server

    # A client timeout leaves the server computing the abandoned request.
    with pytest.raises(ValueError, match="first read failed"), loopback_server(slow_app, shutdown_timeout=0.1) as url:
        with pytest.raises(httpx.ReadTimeout):
            httpx.get(url + "/slow", timeout=0.2, trust_env=False)
        raise ValueError("first read failed")


def test_busy_server_shutdown_reports_failure_without_a_request_failure(slow_app):
    from tools.benchmark_investigation_http import loopback_server

    with (
        pytest.raises(RuntimeError, match="shutdown failed"),
        loopback_server(slow_app, shutdown_timeout=0.1) as url,
        pytest.raises(httpx.ReadTimeout),
    ):
        httpx.get(url + "/slow", timeout=0.2, trust_env=False)


def test_http_validation_rejects_an_empty_or_wrong_binding():
    from tools.benchmark_investigation_http import validate_http_graph

    with pytest.raises(ValueError, match="exact record binding"):
        validate_http_graph({"nodes": [], "edges": []}, "tenant-0", 12)


def test_http_watchdog_reaps_server_and_retains_stop(tmp_path):
    args = SimpleNamespace(
        scratch=tmp_path,
        min_free_gib=1,
        tenants=2,
        repeats=1,
        timeout=0.001,
        max_rss_mib=1024,
        transport="http",
    )
    result = attempt(args, 1000, 2)
    assert result["stopped"] == "timeout"
    assert not list(tmp_path.iterdir())


def test_http_parent_dispatches_worker_and_preserves_receipt(tmp_path):
    args = SimpleNamespace(
        scratch=tmp_path,
        min_free_gib=1,
        tenants=2,
        repeats=1,
        timeout=60,
        max_rss_mib=1024,
        transport="http",
        sustained_seconds=0.2,
        idle_seconds=0.01,
        model_cache_mib=1,
    )
    report = attempt(args, 12, 2)
    assert report["correctness_ok"]
    assert report["transport"] == "http"
    assert report["checks"]["foreign_root_rejected"]
    assert report["scenarios"]["sustained"]["reads"] > 0
    assert report["cache"]["max_bytes"] == 1024 * 1024
    assert any(row["query"] == "after_idle" for row in report["reads"])
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("failure", ["status", "timeout"])
def test_failed_http_requests_retain_prior_reads_and_failure_without_secrets(tmp_path, monkeypatch, failure):
    from tools.benchmark_investigation_http import run_http_workload

    original = httpx.Client.get

    def fail_after_first_reads(client, url, **kwargs):
        if kwargs.get("params", {}).get("depth") == 1:
            fail_after_first_reads.count += 1
            if fail_after_first_reads.count > 2:
                if failure == "timeout":
                    raise httpx.ReadTimeout("secret-must-not-be-retained")
                return httpx.Response(503, content=b"unavailable")
        return original(client, url, **kwargs)

    fail_after_first_reads.count = 0
    monkeypatch.setattr(httpx.Client, "get", fail_after_first_reads)
    progress = tmp_path / "progress.json"
    with pytest.raises(ValueError, match="HTTP concurrent read failed"):
        run_http_workload(tmp_path, rows=12, tenants=2, concurrency=1, repeats=1, progress_path=progress)
    report = json.loads(progress.read_text())
    reads = report["completed_reads"]
    assert len([r for r in reads if r["http_status"] == 200]) == 2
    assert any(r["http_status"] != 200 for r in reads)
    assert "secret-must-not-be-retained" not in progress.read_text()


@pytest.mark.parametrize("capacity, code", [(1, "graph_build_capacity"), (4, "graph_tenant_capacity")])
def test_admission_rejections_are_retained_per_tenant_not_failures(tmp_path, monkeypatch, capacity, code):
    import time

    from tools.benchmark_investigation_http import run_http_workload

    from security_lakehouse import investigation_graph as graph

    original = graph.investigation_graph

    def slow_build(*args, **kwargs):
        # Hold the single slot long enough that concurrent requests must be rejected.
        time.sleep(0.4)
        return original(*args, **kwargs)

    monkeypatch.setattr(graph, "investigation_graph", slow_build)
    report = run_http_workload(
        tmp_path, rows=12, tenants=2, concurrency=4, repeats=1, seed=5, graph_build_concurrency=capacity, graph_queue=0
    )
    assert report["correctness_ok"]
    assert report["admission"] == {
        "graph_build_concurrency": capacity,
        "graph_tenant_concurrency": max(1, capacity // 2),
        "graph_build_timeout_seconds": 60.0,
        "graph_queue_seconds": 0.0,
    }
    assert report["checks"]["admission_slots_released"]
    rejected = [r for r in report["reads"] if r["http_status"] == 503]
    assert rejected
    assert code in {r["error_code"] for r in rejected}
    assert all(r["error_code"] in {"graph_build_capacity", "graph_tenant_capacity"} for r in rejected)
    assert all(r["retry_after"] == "1" for r in rejected)
    for scenario in ("balanced", "skewed"):
        burst = report["scenarios"][scenario]
        for tenant, stats in burst["per_tenant"].items():
            assert stats["admitted"] + sum(stats["rejected"].values()) == stats["submitted"]
            samples = [r for r in report["reads"] if r["query"] == scenario and r["tenant"] == tenant]
            assert stats["admitted"] == sum(r["http_status"] == 200 for r in samples)
        assert burst["admitted"] + burst["rejected"] == burst["reads"]
    assert sum(b["rejected"] for b in report["scenarios"].values()) == len(rejected)


def test_distribution_of_no_samples_is_empty_not_an_error():
    from tools.benchmark_investigation import distribution

    assert distribution([]) == {}


def test_parent_passes_graph_build_concurrency_to_the_worker(tmp_path):
    args = SimpleNamespace(
        scratch=tmp_path,
        min_free_gib=1,
        tenants=1,
        repeats=1,
        timeout=60,
        max_rss_mib=1024,
        transport="http",
        graph_build_concurrency=2,
    )
    report = attempt(args, 12, 1)
    assert report["correctness_ok"]
    assert report["admission"]["graph_build_concurrency"] == 2


def test_http_lifecycle_probes_report_deadline_disconnect_and_recovery(tmp_path, monkeypatch):
    from tools.benchmark_investigation_http import run_http_workload

    # This budget also covers cold reads and recovery under coverage on CI.
    # Keep it shorter than qualification's 60s without imposing a 500ms
    # performance requirement on the unrelated ordinary reads in this test.
    monkeypatch.setattr("security_lakehouse.graph_admission.DEFAULT_TIMEOUT_SECONDS", 5.0)
    report = run_http_workload(
        tmp_path,
        rows=12,
        tenants=1,
        concurrency=1,
        repeats=1,
        client_timeout=20,
        lifecycle_probes=True,
    )
    probes = report["lifecycle_probes"]
    assert probes["deadline"]["http_status"] == 503
    assert probes["deadline"]["error_code"] == "graph_build_timeout"
    assert probes["deadline"]["seconds"] >= 5.0
    assert probes["disconnect"]["abort_reason"] == "disconnected"
    assert probes["disconnect"]["checkpoints"] > 0
    assert probes["disconnect"]["release_seconds"] < 5
    assert probes["slots_released"] and probes["recovery_http_status"] == 200
    assert "Bearer" not in json.dumps(probes)


def test_parent_preserves_http_timeout_and_lifecycle_options(tmp_path):
    args = SimpleNamespace(
        scratch=tmp_path,
        min_free_gib=1,
        tenants=1,
        repeats=1,
        timeout=90,
        max_rss_mib=1024,
        transport="http",
        client_timeout=0.000001,
        lifecycle_probes=False,
    )
    # A tiny timeout must reach the worker instead of silently using its default.
    report = attempt(args, 12, 1)
    assert not report["correctness_ok"]


def test_rate_limited_reads_remain_rejections_in_sustained_measurements():
    from tools.benchmark_investigation_http import summarize_scenario

    samples = [
        {
            "tenant": "tenant-0",
            "http_status": 429,
            "error_code": "rate_limited",
            "seconds": 0.1,
            "client_queue_seconds": 0.2,
            "completion_seconds": 0.3,
        }
    ]
    summary = summarize_scenario(samples, ["tenant-0"], 1, 0, 1)
    assert summary["admitted"] == 0
    assert summary["rejected"] == 1
    assert summary["per_tenant"]["tenant-0"]["rejected"]["rate_limited"] == 1
    assert summary["per_tenant"]["tenant-0"]["max_success_gap_seconds"] == 1
    assert summary["per_tenant"]["tenant-0"]["latency_seconds"] == {}
