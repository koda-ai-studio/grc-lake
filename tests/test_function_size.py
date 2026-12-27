"""Keep composition roots from absorbing the routes, tools, and commands they assemble."""

import ast
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parents[1] / "src" / "security_lakehouse"

LIMIT = 300

# Existing oversized functions may shrink but not grow. Lower a ceiling after
# extracting code from it, and delete the entry once the function fits LIMIT.
CEILINGS = {
    "server_app.py::create_app": 1430,
    "mcp_server.py::build_server": 1720,
    "cli.py::_parser": 1125,
    "api_v1.py::handle_post": 480,
    "api_v1.py::_handle_get": 325,
    "investigation_graph.py::_build_model": 325,
}


def _oversized() -> dict[str, int]:
    found: dict[str, int] = {}
    for path in PACKAGE_DIR.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.end_lineno is not None:
                lines = node.end_lineno - node.lineno + 1
                if lines > LIMIT:
                    found[f"{path.relative_to(PACKAGE_DIR).as_posix()}::{node.name}"] = lines
    return found


def test_functions_stay_within_their_size_budget() -> None:
    over = {name: lines for name, lines in _oversized().items() if lines > CEILINGS.get(name, LIMIT)}
    assert over == {}, "move cohesive code into its own module instead of raising a ceiling"


def test_size_ceilings_have_no_stale_entries() -> None:
    assert set(CEILINGS) <= set(_oversized())
