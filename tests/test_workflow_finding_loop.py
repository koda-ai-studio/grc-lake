"""Findings become approved fix tasks, and fresh evidence retests them without closing them."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from security_lakehouse import workflows
from security_lakehouse.db import remediation
from security_lakehouse.db.base import session_scope
from security_lakehouse.db.repository import create_tenant
from security_lakehouse.execution_mode import server_execution
from security_lakehouse.io import read_jsonl
from security_lakehouse.pipeline import run_pipeline
from security_lakehouse.server_app import create_app
from security_lakehouse.tracking import append_event

RAW = Path(__file__).resolve().parents[1] / "data/raw/security_events.jsonl"
STARTER = "operator@example.test"
APPROVER = "approver@example.test"


def _node(node_id: str, node_type: str, params: dict | None = None, **extra: str) -> dict:
    return {"id": node_id, "node_type": node_type, "params": params or {}, **extra}


def _edge(source: str, target: str, condition: str = "always") -> dict:
    return {"source": source, "target": target, "condition": condition}


LOOP_NODES = [
    _node("t", "trigger.evidence_changed"),
    _node("retest", "check.task_retests"),
    _node("find", "check.open_findings", {"minimum_severity": "high"}),
    _node("gate", "gate.approval", {"title": "Open fix tasks"}),
    _node(
        "task",
        "action.create_task",
        {"violation_id": "{{item.violation_id}}", "owner": "{{item.asset_owner}}", "due_in_days": 14},
        for_each="find",
    ),
]
LOOP_EDGES = [_edge("t", "retest"), _edge("t", "find"), _edge("find", "gate", "failed"), _edge("gate", "task")]


@pytest.fixture
def env(tmp_path):
    app = create_app(tmp_path)
    with session_scope(app.state.sessionmaker) as session:
        tenant = create_tenant(session, slug="loop", name="Loop").id

    def publish(*rows: tuple[str, str, str], minutes_ago: float = 1) -> None:
        base = json.loads(RAW.read_text(encoding="utf-8").splitlines()[0])
        observed = (datetime.now(UTC) - timedelta(minutes=minutes_ago)).isoformat()
        events = []
        for asset, status, severity in rows:
            events.append(
                {
                    **base,
                    "event_id": f"evt-{asset}",
                    "status": status,
                    "severity": severity,
                    "event_time": observed,
                    "entity": {**base["entity"], "asset_id": asset, "owner": f"{asset}-team"},
                    "evidence": {**base["evidence"], "collected_at": observed},
                }
            )
        source = tmp_path / "input.jsonl"
        source.write_text("".join(json.dumps(event) + "\n" for event in events), encoding="utf-8")
        run_pipeline(source, tmp_path, tenant_id=tenant)

    def tasks() -> list[dict]:
        with session_scope(app.state.sessionmaker) as session:
            return [remediation.task_to_dict(row) for row in remediation.list_tasks(session, tenant_id=tenant)]

    def backdate() -> None:
        with session_scope(app.state.sessionmaker) as session:
            for row in remediation.list_tasks(session, tenant_id=tenant):
                row.created_at = datetime.now(UTC) - timedelta(minutes=30)

    with server_execution(tenant):
        yield SimpleNamespace(lake=tmp_path, publish=publish, tasks=tasks, backdate=backdate, app=app, tenant=tenant)


def _save(lake: Path, nodes: list[dict] | None = None, edges: list[dict] | None = None, name: str = "loop") -> None:
    workflows.save_workflow(
        lake,
        workflow_id=name,
        name=name,
        description="",
        nodes=nodes or LOOP_NODES,
        edges=LOOP_EDGES if edges is None else edges,
    )


def _run(lake: Path, name: str = "loop", **kwargs) -> dict:
    return workflows.run_workflow(lake, workflow_id=name, actor=STARTER, **kwargs)


def _result(run: dict, node_id: str) -> dict:
    return next(entry for entry in run["node_results"] if entry["node_id"] == node_id)


def _loop_to_tasks(env) -> dict:
    env.publish(("asset-a", "failed", "critical"), ("asset-b", "failed", "high"))
    _save(env.lake)
    paused = _run(env.lake)
    assert paused["result"] == "awaiting_approval"
    return workflows.approve_workflow_run(env.lake, run_id=paused["run_id"], actor=APPROVER)


def test_a_skipped_approval_gate_blocks_the_steps_behind_it(tmp_path):
    _save(
        tmp_path,
        [
            _node("check", "check.control_pass", {"control_id": "SOC2-CC6.1"}),
            _node("gate", "gate.approval"),
            _node("act", "action.assign_owner", {"violation_id": "v", "assignee": "a"}),
            _node("after", "action.assign_owner", {"violation_id": "w", "assignee": "a"}),
        ],
        [_edge("check", "gate", "passed"), _edge("gate", "act"), _edge("act", "after")],
    )
    run = _run(tmp_path)
    assert [_result(run, node)["result"] for node in ("gate", "act", "after")] == ["skipped"] * 3
    assert not (tmp_path / "gold/violation_tracking.jsonl").exists()


def test_nothing_is_created_until_a_person_approves(env):
    env.publish(("asset-a", "failed", "critical"), ("asset-b", "failed", "high"), ("asset-c", "failed", "low"))
    _save(env.lake)
    paused = _run(env.lake)
    found = _result(paused, "find")["output"]
    assert paused["result"] == "awaiting_approval"
    assert env.tasks() == []
    assert {item["asset_id"] for item in found["items"]} == {"asset-a", "asset-b"}
    assert found["passed"] is False


def test_approval_opens_one_task_per_finding(env):
    approved = _loop_to_tasks(env)
    step = _result(approved, "task")
    created = env.tasks()
    findings = _result(approved, "find")["output"]["items"]
    assert approved["result"] == "ok"
    assert {row["violation_id"] for row in created} == {item["violation_id"] for item in findings}
    assert len(created) == len(findings) == step["output"]["ok_count"]
    by_owner = {row["owner"]: row["priority"] for row in created}
    assert by_owner == {"asset-a-team": "critical", "asset-b-team": "high"}
    assert all(row["due_at"] and row["control_id"] for row in created)
    assert all(item["control_count"] > 1 for item in findings), "one record can fail several controls"
    assert all(control in created[0]["description"] for control in findings[0]["control_ids"])
    assert {row["created_by"] for row in created} == {STARTER}


def test_a_second_run_does_not_reopen_handled_findings(env):
    _loop_to_tasks(env)
    before = {row["id"] for row in env.tasks()}
    again = _run(env.lake)
    found = _result(again, "find")["output"]
    assert again["result"] == "ok"
    assert found["passed"] is True
    assert found["open_count"] == found["already_handled_count"] == len(before)
    assert _result(again, "task")["result"] == "skipped"
    assert {row["id"] for row in env.tasks()} == before


def test_findings_already_waiting_for_approval_are_not_proposed_twice(env):
    env.publish(("asset-a", "failed", "critical"))
    _save(env.lake)
    first = _run(env.lake)
    second = _run(env.lake)
    assert first["result"] == "awaiting_approval"
    assert second["result"] == "ok"
    assert _result(second, "find")["output"]["awaiting_approval_count"] > 0
    _save(env.lake, [*LOOP_NODES, _node("extra", "trigger.cron")])
    assert _run(env.lake)["result"] == "awaiting_approval", "an approval no one can grant must not hide findings"


def test_a_finding_fixed_before_approval_opens_no_task(env):
    env.publish(("asset-a", "failed", "critical"))
    _save(env.lake)
    paused = _run(env.lake)
    env.publish(("asset-a", "passed", "info"))
    approved = workflows.approve_workflow_run(env.lake, run_id=paused["run_id"], actor=APPROVER)
    results = _result(approved, "task")["output"]["results"]
    assert env.tasks() == []
    assert results and all(row["output"]["created"] is False for row in results)
    assert "no longer open" in results[0]["output"]["reason"]


def test_dismissed_findings_are_counted_but_not_proposed(env):
    env.publish(("asset-a", "failed", "critical"))
    _save(env.lake)
    for item in workflows.run_action(env.lake, node_type="check.open_findings")["items"]:
        for violation_id in item["violation_ids"]:
            append_event(env.lake, violation_id=violation_id, actor=STARTER, state="dismissed")
    found = _result(_run(env.lake), "find")["output"]
    assert found["items"] == []
    assert found["dismissed_count"] == found["open_count"] > 0


def test_retest_reports_ready_tasks_but_never_closes_them(env):
    _loop_to_tasks(env)
    env.backdate()
    still_failing = _result(_run(env.lake), "retest")["output"]
    assert still_failing["ready_count"] == 0
    assert still_failing["not_ready_count"] == len(env.tasks())
    assert all(row["reason"] for row in still_failing["not_ready"])

    env.publish(("asset-a", "passed", "info"), ("asset-b", "passed", "info"), minutes_ago=0.5)
    fixed = _result(_run(env.lake), "retest")["output"]
    assert fixed["passed"] is True
    assert fixed["ready_count"] > 0
    assert {item["task_id"] for item in fixed["items"]} <= {row["id"] for row in env.tasks()}
    assert {row["status"] for row in env.tasks()} == {"open"}
    assert all(row["verification_history"] == [] for row in env.tasks())


def test_retest_ignores_evidence_older_than_the_task(env):
    _loop_to_tasks(env)
    env.publish(("asset-a", "passed", "info"), ("asset-b", "passed", "info"), minutes_ago=60)
    assert _result(_run(env.lake), "retest")["output"]["ready_count"] == 0


def test_missing_evidence_is_an_error_not_an_empty_result(env):
    _save(env.lake)
    run = _run(env.lake)
    assert run["result"] == "error"
    assert _result(run, "find")["result"] == "error"
    assert "evidence" in _result(run, "find")["error"]
    assert _result(run, "task")["result"] == "skipped"


def test_preview_lists_tasks_without_creating_them(env):
    env.publish(("asset-a", "failed", "critical"))
    _save(env.lake)
    preview = _run(env.lake, dry_run=True)
    results = _result(preview, "task")["output"]["results"]
    assert results and all(row["output"]["dry_run"] for row in results)
    assert env.tasks() == []


def test_one_failing_item_does_not_stop_the_others(env, monkeypatch):
    env.publish(("asset-a", "failed", "critical"), ("asset-b", "failed", "critical"))
    real = workflows.ACTION_LIBRARY["action.assign_owner"]["handler"]

    def flaky(lake, params, **kwargs):
        if params["assignee"] == "asset-a-team":
            raise RuntimeError("private detail")
        return real(lake, params, **kwargs)

    monkeypatch.setitem(workflows.ACTION_LIBRARY["action.assign_owner"], "handler", flaky)
    _save(
        env.lake,
        [
            _node("find", "check.open_findings"),
            _node(
                "own",
                "action.assign_owner",
                {"violation_id": "{{item.violation_id}}", "assignee": "{{item.asset_owner}}"},
                for_each="find",
            ),
        ],
        [_edge("find", "own")],
    )
    run = _run(env.lake)
    output = _result(run, "own")["output"]
    assert run["result"] == _result(run, "own")["result"] == "error"
    assert output["ok_count"] > 0
    assert output["error_count"] > 0
    assert output["count"] == output["ok_count"] + output["error_count"]
    assert "private detail" not in json.dumps(run)


def test_evidence_text_cannot_pull_a_secret_into_a_message(env, monkeypatch):
    sent: list[dict] = []
    monkeypatch.setattr(workflows, "_http_post", lambda url, **kw: sent.append(kw["body"]) or _OK_RESPONSE)
    env.publish(("{{secret.SLACK_WEBHOOK}}", "failed", "critical"))
    _save(
        env.lake,
        [
            _node("find", "check.open_findings"),
            _node(
                "say",
                "action.slack",
                {"webhook_url": "{{secret.SLACK_WEBHOOK}}", "text": "Fix {{item.asset_id}}"},
                for_each="find",
            ),
        ],
        [_edge("find", "say")],
    )
    run = _run(env.lake)
    assert sent
    assert all("secret" in body["text"] for body in sent)
    assert not any(workflows._SECRET_RE.search(body["text"]) for body in sent)
    assert _result(run, "say")["params"]["webhook_url"] == "{{secret.SLACK_WEBHOOK}}"


_OK_RESPONSE = {
    "status_code": 200,
    "ok": True,
    "response_snippet": "",
    "attempts": 1,
    "idempotency_key": "k",
    "error": None,
}


@pytest.mark.parametrize(
    ("node", "edges", "message"),
    [
        (_node("a", "action.create_task", for_each="ghost"), [_edge("find", "a")], "not a node id"),
        (_node("a", "action.create_task", for_each="find"), [], "upstream"),
        (_node("a", "action.create_task", for_each="t"), [_edge("t", "a")], "list of items"),
        (_node("a", "gate.approval", for_each="find"), [_edge("find", "a")], "only action"),
        (_node("a", "action.create_task", {"violation_id": "{{item.x}}"}), [_edge("find", "a")], "for_each"),
    ],
)
def test_an_invalid_loop_cannot_be_saved(tmp_path, node, edges, message):
    nodes = [_node("t", "trigger.cron"), _node("find", "check.open_findings"), node]
    with pytest.raises(ValueError, match=message):
        _save(tmp_path, nodes, edges)


def test_tasks_need_the_application_database(tmp_path):
    (tmp_path / "gold").mkdir()
    _save(tmp_path, [_node("t", "trigger.cron"), _node("retest", "check.task_retests")], [_edge("t", "retest")])
    run = workflows.run_workflow(tmp_path, workflow_id="loop")
    assert run["result"] == "error"
    assert "database" in _result(run, "retest")["error"]


def test_the_starter_cannot_approve_a_later_gate(env):
    env.publish(("asset-a", "failed", "critical"))
    _save(
        env.lake,
        [_node("one", "gate.approval"), _node("two", "gate.approval"), _node("find", "check.open_findings")],
        [_edge("one", "two"), _edge("two", "find")],
    )
    second = workflows.approve_workflow_run(env.lake, run_id=_run(env.lake)["run_id"], actor=APPROVER)
    assert second["result"] == "awaiting_approval"
    with pytest.raises(workflows.ApprovalConflict, match="independent"):
        workflows.approve_workflow_run(env.lake, run_id=second["run_id"], actor=STARTER)


def test_signed_in_people_run_and_approve_the_loop(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from security_lakehouse.db.repository import create_api_key, create_user
    from test_agent_decision_authority import human

    monkeypatch.setenv("GRC_LAKE_COOKIE_SIGNING_KEY", "x" * 48)
    app = create_app(tmp_path)
    client = TestClient(app, base_url="https://testserver")
    tokens = {}
    with session_scope(app.state.sessionmaker) as session:
        tenant = create_tenant(session, slug="loop", name="Loop").id
        for email, role in ((STARTER, "contributor"), (APPROVER, "security_admin")):
            user = create_user(session, tenant_id=tenant, email=email, role=role)
            tokens[email] = create_api_key(session, tenant_id=tenant, user_id=user.id)[1]
    raw = json.loads(RAW.read_text(encoding="utf-8").splitlines()[0])
    source = tmp_path / "input.jsonl"
    source.write_text(json.dumps({**raw, "status": "failed", "severity": "critical"}) + "\n", encoding="utf-8")
    run_pipeline(source, tmp_path, tenant_id=tenant)
    _save(tmp_path)

    starter = {"Authorization": f"Bearer {tokens[STARTER]}"}
    approver = human(app, tokens[APPROVER])
    paused = client.post("/api/v1/workflows/loop/run", json={"actor": "someone-else"}, headers=starter)
    assert paused.status_code == 201, paused.text
    run = paused.json()["data"]
    assert run["result"] == "awaiting_approval"
    url = f"/api/v1/workflows/runs/{run['run_id']}/approve"
    assert client.post(url, json={}, headers=starter).status_code in {401, 403}
    approved = client.post(url, json={}, headers=approver)
    assert approved.json()["data"]["result"] == "ok", approved.text
    tasks = client.get("/api/v1/remediation/tasks", headers=approver).json()["data"]
    assert [(task["created_by"], task["status"], task["priority"]) for task in tasks] == [(STARTER, "open", "critical")]

    direct = client.post(
        "/api/v1/workflows/actions/run",
        json={"node_type": "action.create_task", "params": {"violation_id": tasks[0]["violation_id"]}},
        headers=approver,
    )
    if direct.status_code == 201:
        assert direct.json()["data"]["created"] is False


def test_untriaged_only_leaves_out_findings_someone_already_picked_up(env):
    env.publish(("asset-a", "failed", "critical"), ("asset-b", "failed", "critical"))
    params = {"untriaged_only": True}
    first = workflows.run_action(env.lake, node_type="check.open_findings", params=params)["items"][0]
    append_event(env.lake, violation_id=first["violation_id"], actor=STARTER, state="triaged", assignee="owner")
    found = workflows.run_action(env.lake, node_type="check.open_findings", params=params)
    assert found["triaged_count"] == 1
    assert first["violation_id"] not in {item["violation_id"] for item in found["items"]}
    assert workflows.run_action(env.lake, node_type="check.open_findings")["count"] == 2


def test_a_retest_that_cannot_run_says_why(env):
    _loop_to_tasks(env)
    with server_execution("another-tenant"):
        run_pipeline(env.lake / "input.jsonl", env.lake, tenant_id="another-tenant")
    retest = _result(_run(env.lake), "retest")
    assert retest["result"] == "error"
    assert "owned by this tenant" in retest["error"]


@pytest.mark.parametrize(
    ("template", "item"),
    [
        ("Fix {{item.a}}", {"a": "{{secret.DB}}"}),
        ("Fix {{item.a}}", {"a": "{{{secret.DB}}}"}),
        ("Fix {{item.a}}", {"a": "{{{{{secret.DB}}}}}"}),
        ("{{item.a}}{{item.b}}", {"a": "x{", "b": "{secret.DB}}"}),
        ("{{item.a}}{{item.b}}", {"a": "{{secret.", "b": "DB}}"}),
        ("{ {{item.a}}", {"a": "{ {{ secret.DB }}"}),
        ("{{secret.{{item.a}}}}", {"a": "DB"}),
        ("{{hook.output.response_snippet}}", {}),
    ],
)
def test_substituted_text_never_forms_a_secret_token(template, item):
    outputs = {"hook": {"response_snippet": '{"note": "{{{secret.DB}}"}'}}
    text = workflows._substitute_variables({"text": template}, outputs, item)["text"]
    assert not workflows._SECRET_RE.search(text)


def test_substitution_keeps_json_and_the_authors_own_secrets():
    outputs = {"hook": {"response_snippet": '{"a": {"b": {}}}'}}
    params = {
        "body": '{"token": "{{secret.DB}}", "reply": {{hook.output.response_snippet}}, "x": "{{item.a}}{{secret.DB}}"}'
    }
    text = workflows._substitute_variables(params, outputs, {"a": "{"})["body"]
    assert text == '{"token": "{{secret.DB}}", "reply": {"a": {"b": {}}}, "x": "{{{secret.DB}}"}'


def test_a_task_is_not_ready_when_its_own_asset_was_not_retested(env):
    from security_lakehouse.remediation_verification import verify_task

    _loop_to_tasks(env)
    env.backdate()
    env.publish(("asset-b", "passed", "info"), minutes_ago=0.5)
    retest = _result(_run(env.lake), "retest")["output"]
    assert [row["violation_id"].endswith(":evt-asset-b") for row in retest["items"]] == [True]
    assert [row["reason"] for row in retest["not_ready"]] == ["the record that failed was not collected again"]
    options = {"tenant_id": env.tenant, "reviewer_id": "r", "reviewer": "r@example.test"}
    with session_scope(env.app.state.sessionmaker) as session:
        missing = retest["not_ready"][0]["task_id"]
        with pytest.raises(ValueError, match="not collected again.*note"):
            verify_task(session, env.lake, task_id=missing, **options)
        closed = verify_task(session, env.lake, task_id=missing, note="The server was retired.", **options)
        ready = verify_task(session, env.lake, task_id=retest["items"][0]["task_id"], **options)
        receipts = [json.loads(task.verification_history)[0] for task in (closed, ready)]
    assert [receipt["finding_retested"] for receipt in receipts] == [False, True]


def test_a_note_cannot_close_a_task_whose_record_came_back_without_a_pass(env):
    from security_lakehouse.remediation_verification import verify_task

    _loop_to_tasks(env)
    env.backdate()
    env.publish(("asset-a", "observed", "info"), ("asset-b", "passed", "info"), minutes_ago=0.5)
    task_id = next(row["id"] for row in env.tasks() if row["violation_id"].endswith(":evt-asset-a"))
    with (
        session_scope(env.app.state.sessionmaker) as session,
        pytest.raises(ValueError, match="does not pass|must pass"),
    ):
        verify_task(
            session,
            env.lake,
            tenant_id=env.tenant,
            task_id=task_id,
            reviewer_id="r",
            reviewer="r@example.test",
            note="Trust me.",
        )


def test_new_tasks_are_retested_even_when_older_ones_stay_open(env):
    _loop_to_tasks(env)
    env.backdate()
    oldest = env.tasks()[-1]["violation_id"].rpartition(":evt-")[2]
    env.publish(
        *((asset, "failed" if asset == oldest else "passed", "critical") for asset in ("asset-a", "asset-b")),
        minutes_ago=0.5,
    )
    with session_scope(env.app.state.sessionmaker) as session:
        rows = {
            row.violation_id.rpartition(":evt-")[2]: row
            for row in remediation.list_tasks(session, tenant_id=env.tenant)
        }
        for asset, row in rows.items():
            row.control_id = "SOC2-CC6.1" if asset == oldest else "SOC2-CC6.2"
    retest = workflows.run_action(env.lake, node_type="check.task_retests", params={"limit": 1})
    assert retest["ready_count"] + retest["not_ready_count"] == retest["open_task_count"] == 2


def test_a_delivery_the_receiver_refused_is_an_error_in_a_repeat(env, monkeypatch):
    refused = {**_OK_RESPONSE, "ok": False, "status_code": 500, "error": "HTTP 500"}
    monkeypatch.setattr(workflows, "_http_post", lambda url, **kw: refused)
    env.publish(("asset-a", "failed", "critical"))
    _save(
        env.lake,
        [
            _node("find", "check.open_findings"),
            _node("say", "action.slack", {"webhook_url": "https://hooks.example.test", "text": "x"}, for_each="find"),
        ],
        [_edge("find", "say")],
    )
    output = _result(_run(env.lake), "say")["output"]
    assert (output["ok_count"], output["error_count"], output["passed"]) == (0, 1, False)
    assert output["results"][0]["error"] == "HTTP 500"


def test_tasks_are_refused_for_an_organization_the_server_does_not_have(env):
    env.publish(("asset-a", "failed", "critical"))
    violation = workflows.run_action(env.lake, node_type="check.open_findings")["items"][0]["violation_id"]
    with server_execution("missing-organization"), pytest.raises(ValueError, match="--all-tenants"):
        workflows.run_action(env.lake, node_type="action.create_task", params={"violation_id": violation})
    assert env.tasks() == []


def test_auditors_do_not_see_who_ran_or_approved_a_workflow(env):
    from security_lakehouse.data_policy import redact_payload

    env.publish(("asset-a", "failed", "critical"))
    _save(env.lake)
    preview = _run(env.lake, dry_run=True)
    paused = _run(env.lake)
    workflows.approve_workflow_run(env.lake, run_id=paused["run_id"], actor=APPROVER)
    seen = json.dumps(redact_payload([preview, *workflows.list_runs(env.lake)], role="auditor"))
    assert STARTER not in seen
    assert APPROVER not in seen
    assert "asset-a-team" not in seen


@pytest.mark.parametrize("gate", ["gate.approval", "trigger.cron"])
def test_a_branch_not_taken_does_not_block_steps_after_an_approval(tmp_path, gate):
    _save(
        tmp_path,
        [
            _node("check", "check.control_pass", {"control_id": "SOC2-CC6.1"}),
            _node("notify", "action.assign_owner", {"violation_id": "v", "assignee": "a"}),
            _node("pause", gate),
            _node("join", "action.assign_owner", {"violation_id": "w", "assignee": "a"}),
        ],
        [
            _edge("check", "notify", "passed"),
            _edge("check", "pause", "failed"),
            _edge("notify", "join"),
            _edge("pause", "join"),
        ],
    )
    run = _run(tmp_path)
    if gate == "gate.approval":
        run = workflows.approve_workflow_run(tmp_path, run_id=run["run_id"], actor=APPROVER)
    assert _result(run, "notify")["result"] == "skipped"
    assert _result(run, "join")["result"] == "ok"


def test_opening_many_tasks_does_not_regroup_findings_or_load_unrelated_tasks(env, monkeypatch):
    from security_lakehouse import workflow_remediation

    reads: list[Path] = []
    real = workflow_remediation.violations_with_framework
    monkeypatch.setattr(
        workflow_remediation, "violations_with_framework", lambda lake: reads.append(lake) or real(lake)
    )
    monkeypatch.setattr(remediation, "list_tasks", lambda *args, **kwargs: pytest.fail("loaded every task"))
    env.publish(*((f"asset-{number}", "failed", "critical") for number in range(4)))
    found = workflow_remediation._failing_records(env.lake)
    for record in found * 2:
        workflows.run_action(
            env.lake, node_type="action.create_task", params={"violation_id": record["violation_ids"][-1]}
        )
    monkeypatch.undo()
    assert len(env.tasks()) == len(found) == 4
    assert len(reads) == 1


def test_the_task_steps_do_not_import_their_callers():
    """Counts imports inside functions too: a hidden cycle is still a cycle."""
    import ast

    package = Path(workflows.__file__).parent
    seen: dict[str, str] = {}
    pending = [("workflow_remediation", "")]
    while pending:
        module, importer = pending.pop()
        path = package.joinpath(*module.split(".")).with_suffix(".py")
        if module in seen or not path.is_file():
            continue
        seen[module] = importer
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.ImportFrom) or not (node.module or "").startswith("security_lakehouse"):
                continue
            base = (node.module or "").removeprefix("security_lakehouse").lstrip(".")
            names = [base] if base else []
            names += [f"{base}.{alias.name}".lstrip(".") for alias in node.names]
            pending.extend((name, module) for name in names)
    assert not {"workflows", "api_v1"} & set(seen), {m: seen[m] for m in ("workflows", "api_v1") if m in seen}


def test_fix_task_steps_work_on_a_local_server_without_sign_in(env):
    from security_lakehouse.auth.authority import INSECURE_IDENTITY

    env.publish(("asset-a", "failed", "critical"))
    with server_execution(INSECURE_IDENTITY.tenant_id):
        run_pipeline(env.lake / "input.jsonl", env.lake, tenant_id=INSECURE_IDENTITY.tenant_id)
        found = workflows.run_action(env.lake, node_type="check.open_findings")
        assert found["count"] == 1
        params = {"violation_id": found["items"][0]["violation_id"]}
        assert workflows.run_action(env.lake, node_type="action.create_task", params=params)["created"]
        assert workflows.run_action(env.lake, node_type="check.task_retests")["open_task_count"] == 1
    assert env.tasks() == []


def test_retesting_many_tasks_checks_each_control_once(env, monkeypatch):
    from security_lakehouse import connector_errors
    from security_lakehouse.remediation_verification import retest_tasks

    env.publish(("asset-a", "passed", "info"), minutes_ago=0.5)
    tests = read_jsonl(env.lake / "gold/control_tests.jsonl")
    control = next(row["control_id"] for row in tests if row["result"] == "pass")
    checked = []
    gaps = connector_errors.collection_gaps
    monkeypatch.setattr(connector_errors, "collection_gaps", lambda rows: checked.append(1) or gaps(rows))
    with session_scope(env.app.state.sessionmaker) as session:
        tasks = [
            remediation.create_task(session, tenant_id=env.tenant, title=f"Fix {index}", control_id=control)
            for index in range(5)
        ]
        for task in tasks[:3]:
            task.created_at = datetime.now(UTC) - timedelta(minutes=30)
        results = retest_tasks(env.lake, tasks, tenant_id=env.tenant)
    assert [reason is None for _task, reason in results] == [True] * 3 + [False] * 2
    assert len(checked) == 1


def test_the_owner_preview_does_not_name_the_assignee_in_text(tmp_path):
    preview = workflows.run_action(
        tmp_path, node_type="action.assign_owner", params={"violation_id": "v", "assignee": "sam"}, dry_run=True
    )
    assert "sam" not in preview["would"]
    assert preview["assignee"] == "sam"
