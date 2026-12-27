"""Reject copy-pasted functions: a fix to one copy silently misses the others."""

import ast
from collections import defaultdict
from pathlib import Path

from starlette.responses import Response

from security_lakehouse.auth.sessions import SESSION_COOKIE, set_session_cookie

PACKAGE_DIR = Path(__file__).resolve().parents[1] / "src" / "security_lakehouse"

MIN_LINES = 5


def _duplicates() -> list[list[str]]:
    groups: dict[str, list[str]] = defaultdict(list)
    for path in sorted(PACKAGE_DIR.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            body = node.body[1:] if ast.get_docstring(node) is not None else node.body
            if not body or (body[-1].end_lineno or 0) - body[0].lineno + 1 < MIN_LINES:
                continue
            key = "|".join([ast.dump(node.args), *(ast.dump(statement) for statement in body)])
            groups[key].append(f"{path.relative_to(PACKAGE_DIR).as_posix()}::{node.name}")
    return [names for names in groups.values() if len(names) > 1]


def test_no_function_is_copied_between_modules() -> None:
    assert _duplicates() == [], "share one implementation instead of copying it"


def test_session_cookie_is_http_only_lax_and_secure_when_asked(monkeypatch) -> None:
    monkeypatch.setenv("GRC_LAKE_COOKIE_SIGNING_KEY", "x" * 48)
    for secure in (True, False):
        response = Response()
        set_session_cookie(response, "tops_sess_" + "0" * 64, secure=secure)
        header = response.headers["set-cookie"]
        assert header.startswith(f"{SESSION_COOKIE}=")
        assert "HttpOnly" in header and "samesite=lax" in header.lower() and "Path=/" in header
        assert ("Secure" in header) is secure
