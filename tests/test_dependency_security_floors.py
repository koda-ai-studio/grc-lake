"""Locked dependencies stay at or above the releases that fix reachable advisories."""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

from packaging.requirements import Requirement
from packaging.version import Version

ROOT = Path(__file__).parents[1]


def test_snowflake_connector_excludes_write_pandas_identifier_injection() -> None:
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    [locked] = [p["version"] for p in lock["package"] if p["name"] == "snowflake-connector-python"]
    assert Version(locked) >= Version("5.2.0")

    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    declared = [
        requirement
        for group in project["optional-dependencies"].values()
        for requirement in map(Requirement, group)
        if requirement.name == "snowflake-connector-python"
    ]
    assert declared
    for requirement in declared:
        assert not requirement.specifier.contains("5.1.0")
        assert not requirement.specifier.contains("4.7.1")


def test_pyarrow_excludes_the_vulnerable_brotli_decoder() -> None:
    """Lake files are untrusted input; releases before 26.0.1 bundle a decoder with CVE-2026-111497."""
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    locked = [p["version"] for p in lock["package"] if p["name"] == "pyarrow"]
    assert locked
    assert all(Version(version) >= Version("26.0.1") for version in locked)

    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    declared = [
        requirement
        for group in project["optional-dependencies"].values()
        for requirement in map(Requirement, group)
        if requirement.name == "pyarrow"
    ]
    assert declared
    assert not any(requirement.specifier.contains("26.0.0") for requirement in declared)


def test_console_selector_parser_excludes_quadratic_parsing() -> None:
    lock = json.loads((ROOT / "app/web/package-lock.json").read_text(encoding="utf-8"))
    versions = {
        package["version"]
        for path, package in lock["packages"].items()
        if path.endswith("node_modules/postcss-selector-parser")
    }
    assert versions
    assert all(Version(version) >= Version("7.1.8") for version in versions)


def test_runtime_python_package_includes_the_cve_2026_147483_fix() -> None:
    pins = dict(
        line.split("=", 1) for line in (ROOT / "tools/runtime-packages.txt").read_text(encoding="utf-8").splitlines()
    )
    snapshot = pins["python-3.14-base"].split("_git", 1)[1].split("-r", 1)[0]
    assert snapshot >= "20261216"


def test_the_only_audit_exception_is_the_unfixed_pillow_imagemath_advisory() -> None:
    for path in (".github/workflows/ci.yml", "Makefile"):
        text = (ROOT / path).read_text(encoding="utf-8")
        assert re.findall(r"--ignore-vuln[ =](\S+)", text) == ["CVE-2026-137940"], path

    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    [locked] = [p["version"] for p in lock["package"] if p["name"] == "pillow"]
    assert locked == "13.0.0", "Pillow changed: remove the CVE-2026-137940 audit exception and this test"

    users = [
        str(path.relative_to(ROOT))
        for folder in ("src", "tools")
        for path in (ROOT / folder).rglob("*.py")
        if "ImageMath" in path.read_text(encoding="utf-8")
    ]
    assert users == [], "The CVE-2026-137940 audit exception assumes ImageMath is never used"
