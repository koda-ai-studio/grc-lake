"""Link pagination must preserve cursors and distinguish exact relation tokens."""

import pytest

from security_lakehouse import netguard
from security_lakehouse.connectors_okta import OktaClient
from security_lakehouse.ingestion.paginate import next_link_url
from test_connector_inbound import _FakeResp


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ('<https://org.okta.com/users?after=a,b;c>; rel="next"', "https://org.okta.com/users?after=a,b;c"),
        ('<https://org.okta.com/next>; title="one, two; three"; rel="prev next"', "https://org.okta.com/next"),
        ('<https://org.okta.com/next>; REL = "NEXT"', "https://org.okta.com/next"),
        ('<https://org.okta.com/other>; rel="next-page"', None),
        ('<https://org.okta.com/other>; title="rel=next"; rel="self"', None),
        ('<https://org.okta.com/other>; rel="self"; rel="next"', None),
        ('<https://org.okta.com/other>; rel="next"; anchor="/different-context"', None),
        ("<https://org.okta.com/self>; rel=self, <https://org.okta.com/next>; rel=next", "https://org.okta.com/next"),
        ("", None),
    ],
)
def test_link_relation_and_quoted_delimiters(header, expected):
    assert next_link_url(header) == expected


@pytest.mark.parametrize(
    "header",
    [
        '<https://org.okta.com/private-marker; rel="next"',
        '<https://org.okta.com/private-marker>; rel="next',
        "private-marker",
        "<https://org.okta.com/a>; rel=next, <https://org.okta.com/b>; rel=next",
    ],
)
def test_broken_or_ambiguous_links_fail_without_exposing_cursors(header):
    with pytest.raises(ValueError, match="pagination") as caught:
        next_link_url(header)
    assert "private-marker" not in str(caught.value)


def test_okta_collects_both_pages_for_multi_relation_next(monkeypatch):
    urls = []
    pages = iter(
        [
            _FakeResp([{"id": "u1"}], {"Link": '<https://org.okta.com/api/v1/users?after=a,b>; rel="prev next"'}),
            _FakeResp([{"id": "u2"}]),
        ]
    )

    def open_page(request, **kwargs):
        urls.append(request.full_url)
        return next(pages)

    monkeypatch.setattr(netguard, "open_public", open_page)
    assert OktaClient("https://org.okta.com", token="synthetic").users() == [{"id": "u1"}, {"id": "u2"}]
    assert urls[-1].endswith("after=a,b")


def test_multi_relation_link_does_not_bypass_origin_guard(monkeypatch):
    calls = []

    def open_page(request, **kwargs):
        calls.append(request.full_url)
        return _FakeResp([{"id": "u1"}], {"Link": '<https://foreign.example/users>; rel="prev next"'})

    monkeypatch.setattr(netguard, "open_public", open_page)
    with pytest.raises(ValueError, match="foreign pagination origin"):
        OktaClient("https://org.okta.com", token="synthetic").users()
    assert len(calls) == 1


@pytest.mark.parametrize("malformed", [False, True])
def test_link_collection_reaches_pipeline_or_records_failure(tmp_path, monkeypatch, malformed):
    import json

    from security_lakehouse.connector_runner import ConnectorSyncError, run_connector_sync
    from security_lakehouse.connector_state import append_config_event, latest_run
    from security_lakehouse.connectors_okta import OktaFixtureClient
    from test_okta_connector import FIXTURE

    users = json.loads((FIXTURE / "users.json").read_text())
    link = '<https://org.okta.com/api/v1/users?after=a,b>; rel="prev next"'
    if malformed:
        link = link[:-1]
    pages = iter([_FakeResp(users[:1], {"Link": link}), _FakeResp(users[1:])])
    monkeypatch.setattr(netguard, "open_public", lambda *a, **k: next(pages))
    monkeypatch.setattr(
        OktaFixtureClient, "users", lambda self: OktaClient("https://org.okta.com", token="synthetic").users()
    )
    append_config_event(tmp_path, connector_id="okta-identity", state="enabled", actor="test")
    if malformed:
        with pytest.raises(ConnectorSyncError):
            run_connector_sync(tmp_path, connector_id="okta-identity", fixture_dir=FIXTURE)
        assert latest_run(tmp_path, "okta-identity")["result"] == "error"
        assert not (tmp_path / "gold/ccf_assessment.json").exists()
    else:
        result = run_connector_sync(tmp_path, connector_id="okta-identity", fixture_dir=FIXTURE)
        assert result.result == "ok"
        assert result.evidence_count == 8
        assert (tmp_path / "gold/ccf_assessment.json").exists()
