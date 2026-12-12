"""Optional agent dependencies must exclude the unpatched orjson parser."""

from __future__ import annotations

import tomllib
from pathlib import Path


def test_agent_dependency_lock_excludes_unpatched_orjson() -> None:
    lock = tomllib.loads((Path(__file__).parents[1] / "uv.lock").read_text())
    assert "orjson" not in {package["name"] for package in lock["package"]}
