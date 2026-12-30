"""A group or user the provider will not let us read is a collection gap, never an empty answer."""

from __future__ import annotations

import io
import json
import urllib.error
from pathlib import Path
from typing import Any

import pytest

from security_lakehouse import connectors_google_workspace as google
from security_lakehouse import connectors_okta as okta
from security_lakehouse.connector_errors import collection_gaps
from security_lakehouse.connector_runner import CONNECTOR_RAW_FILE, run_connector_sync
from security_lakehouse.connector_state import append_config_event
from security_lakehouse.io import read_jsonl
from security_lakehouse.validation import validate_raw_events

FIXTURES = Path(__file__).parent / "fixtures"
FAILURES = [(403, "permission_denied"), (429, "rate_limited"), (503, "provider_error")]
GROUPS = {
    "owned": [{"email": "a@example.com", "role": "OWNER"}],
    "blocked": [{"email": "b@example.com", "role": "OWNER"}],
    "empty": [],
    "plain": [{"email": "c@example.com", "role": "MEMBER"}],
}


def _error(status: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("https://example.com", status, "secret detail", {"Retry-After": "0"}, None)  # type: ignore[arg-type]


@pytest.fixture
def directory(monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    """The real client over a stubbed network; ``refused`` maps a group id to its HTTP status."""
    refused: dict[str, int] = {}
    monkeypatch.setattr("security_lakehouse.ingestion.backoff.time.sleep", lambda *_: None)

    def respond(request: Any, **_kwargs: Any) -> Any:
        url = request.full_url
        if "/users?" in url:
            payload: dict[str, Any] = {"users": []}
        elif "/members?" in url:
            group = url.split("/groups/")[1].split("/")[0]
            if group in refused:
                raise _error(refused[group])
            payload = {"members": GROUPS[group]} if GROUPS[group] else {}
        else:
            payload = {"groups": [{"id": name, "name": name} for name in GROUPS]}
        return io.BytesIO(json.dumps(payload).encode())

    monkeypatch.setattr("security_lakehouse.netguard.open_public", respond)
    return refused


def _groups() -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    rows = google.collect_google_workspace_evidence(google.GoogleWorkspaceClient("C123", access_token="synthetic"))
    assert validate_raw_events(rows) == []
    return rows, {row["attributes"]["group_id"]: row for row in rows if "group_id" in row["attributes"]}


@pytest.mark.parametrize(("status", "reason"), FAILURES)
def test_an_unreadable_group_is_a_gap_and_the_others_are_still_read(
    directory: dict[str, int], status: int, reason: str
) -> None:
    directory["blocked"] = status
    rows, groups = _groups()
    blocked = groups.pop("blocked")
    assert blocked["status"] == "not_evaluated"
    for claim in ("member_count", "member_emails", "member_roles", "has_elevated_role"):
        assert blocked["attributes"][claim] is None
    assert blocked["attributes"]["membership_read_complete"] is False
    [gap] = collection_gaps(rows)
    assert (gap["collection"], gap["reason"]) == ("group_members", reason)
    assert "secret detail" not in json.dumps(rows)
    assert {name: row["status"] for name, row in groups.items()} == {
        "owned": "open",
        "empty": "observed",
        "plain": "observed",
    }


def test_a_group_that_really_is_empty_is_recorded_as_empty(directory: dict[str, int]) -> None:
    rows, groups = _groups()
    assert collection_gaps(rows) == []
    assert groups["empty"]["attributes"]["member_count"] == 0
    assert groups["empty"]["attributes"]["member_roles"] == []
    assert groups["empty"]["attributes"]["membership_read_complete"] is True


def test_many_unreadable_groups_report_one_gap_per_reason(directory: dict[str, int]) -> None:
    directory.update(owned=403, blocked=403, plain=500)
    rows, _groups_by_id = _groups()
    gaps = {
        row["attributes"]["reason"]: row["attributes"]["unreadable"] for row in rows if "reason" in row["attributes"]
    }
    assert gaps == {"permission_denied": 2, "provider_error": 1}


@pytest.mark.parametrize(("status", "reason"), FAILURES)
@pytest.mark.parametrize(
    ("connector", "client", "method", "collection"),
    [
        ("google-workspace-identity", google.GoogleWorkspaceFixtureClient, "members", "group_members"),
        ("okta-identity", okta.OktaFixtureClient, "factors", "user_factors"),
    ],
)
def test_the_sync_is_marked_partial_until_the_read_recovers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    connector: str,
    client: Any,
    method: str,
    collection: str,
    status: int,
    reason: str,
) -> None:
    lake = tmp_path / "lake"
    fixture = FIXTURES / connector.rsplit("-", 1)[0].replace("-", "_")
    append_config_event(lake, connector_id=connector, state="enabled", actor="test", credentials={}, options={})

    def sync() -> Any:
        return run_connector_sync(lake, connector_id=connector, fixture_dir=fixture, materialize=False)

    def refuse(self: Any, item: str) -> Any:
        raise _error(status)

    with monkeypatch.context() as patched:
        patched.setattr(client, method, refuse)
        run = sync().run
    assert run["metadata"]["partial"] is True
    assert (collection, reason) in {(gap["collection"], gap["reason"]) for gap in run["metadata"]["coverage_gaps"]}

    assert not sync().run["metadata"].get("partial")
    assert not collection_gaps(read_jsonl(lake / CONNECTOR_RAW_FILE))


def test_an_unreadable_factor_list_claims_no_factors(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(self: Any, user_id: str) -> Any:
        raise _error(403)

    monkeypatch.setattr(okta.OktaFixtureClient, "factors", refuse)
    rows = okta.collect_okta_evidence(okta.OktaFixtureClient(FIXTURES / "okta"))
    assert validate_raw_events(rows) == []
    enrollment = [row for row in rows if row["event_type"] == "okta.identity.mfa_enrollment"]
    assert enrollment
    for row in enrollment:
        assert row["status"] == "not_evaluated"
        assert row["attributes"]["active_factor_count"] is None
        assert row["attributes"]["factor_types"] is None
