"""Automation exports either publish a complete file or retain the old one."""

import pytest

from security_lakehouse import finding_exports
from security_lakehouse.cli import main
from test_api_v1 import _seed_lake


def args(lake, out=None, *extra):
    result = ["assessment", "violations", "--lake", str(lake), "--format", "jsonl"]
    if out is not None:
        result += ["--out", str(out)]
    return result + list(extra)


def test_cli_failed_render_preserves_previous_export(tmp_path, monkeypatch):
    lake = tmp_path / "lake"
    lake.mkdir()
    _seed_lake(lake)
    out = tmp_path / "findings.jsonl"
    out.write_text("previous export\n")

    def broken_rows(_rows):
        yield '{"partial":true}\n'
        raise OSError("simulated export failure")

    monkeypatch.setattr(finding_exports, "render_jsonl", broken_rows)
    assert main(args(lake, out)) == 1
    assert out.read_text() == "previous export\n"
    assert sorted(path.name for path in tmp_path.iterdir()) == ["findings.jsonl", "lake"]


def test_cli_export_cannot_overwrite_lake_evidence(tmp_path):
    _seed_lake(tmp_path)
    out = tmp_path / "gold/control_posture.jsonl"
    before = out.read_bytes()
    assert main(args(tmp_path, out)) == 1
    assert out.read_bytes() == before


def test_cli_export_rejects_symlink_destination(tmp_path):
    lake = tmp_path / "lake"
    lake.mkdir()
    _seed_lake(lake)
    target = tmp_path / "private.txt"
    target.write_text("retain")
    link = tmp_path / "findings.jsonl"
    link.symlink_to(target)
    assert main(args(lake, link)) == 1
    assert target.read_text() == "retain"


@pytest.mark.parametrize("to_file", [False, True])
def test_cli_require_complete_rejects_truncation_before_output(tmp_path, monkeypatch, capsys, to_file):
    out = tmp_path / "findings.jsonl" if to_file else None
    if out:
        out.write_text("retain")
    monkeypatch.setattr(
        finding_exports,
        "prepare_export",
        lambda *a, **kw: finding_exports.FindingExport(
            chunks=iter(["partial"]),
            media_type="application/x-ndjson",
            filename="f.jsonl",
            limit=1,
            total_count=2,
            truncated=True,
        ),
    )
    assert main(args(tmp_path / "lake", out, "--require-complete")) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "truncated" in captured.err
    if out:
        assert out.read_text() == "retain"


def test_cli_complete_export_is_private_and_parseable(tmp_path):
    import json

    lake = tmp_path / "lake"
    lake.mkdir()
    _seed_lake(lake)
    out = tmp_path / "findings.jsonl"
    assert main(args(lake, out, "--require-complete")) == 0
    assert json.loads(out.read_text())["finding_id"] == "SOC2-CC6.1:evt-001"
    assert out.stat().st_mode & 0o077 == 0


def test_cli_export_rejects_parent_alias_into_lake(tmp_path):
    lake = tmp_path / "lake"
    lake.mkdir()
    _seed_lake(lake)
    alias = tmp_path / "alias"
    alias.symlink_to(lake, target_is_directory=True)
    assert main(args(lake, alias / "new-export.jsonl")) == 1
    assert not (lake / "new-export.jsonl").exists()


def test_cli_require_complete_rejects_json_without_writing(tmp_path, capsys):
    assert main(["assessment", "violations", "--lake", str(tmp_path), "--require-complete"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "csv or jsonl" in captured.err
