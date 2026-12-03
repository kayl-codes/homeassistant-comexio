"""An assert checks one equality or identity, so a failure says which value is off (SonarCloud S9073).

A chain like `assert a == b == c` is two checks that read as one comparison; with one assert per pair each of them
fails under its own line. Ruff's PT018 flags `and` / `or` only, so this test counts the comparison operators.

Chains of ordering operators only (`assert 0 < x <= 10`) state one range or one order and stay allowed; a chain is
flagged as soon as one of its operators is `==`, `!=`, `is` or `is not`. Only what stands in the assert statement is
read: a chain inside a helper that the assert calls is not followed.
"""

import ast
from pathlib import Path

TESTS = Path(__file__).parents[1]
_EQUALITY_OPS = (ast.Eq, ast.NotEq, ast.Is, ast.IsNot)


def _is_equality_chain(node: ast.AST) -> bool:
    return isinstance(node, ast.Compare) and len(node.ops) > 1 and any(isinstance(op, _EQUALITY_OPS) for op in node.ops)


def _chains(source: str) -> list[tuple[int, str]]:
    """Return (line, expression) of every equality chain that is part of an assert's condition."""
    return [
        (node.lineno, ast.unparse(node))
        for statement in ast.walk(ast.parse(source))
        if isinstance(statement, ast.Assert)
        for node in ast.walk(statement.test)
        if _is_equality_chain(node)
    ]


def test_detector_flags_equality_and_identity_chains_only() -> None:
    flagged = [
        "assert a == b == c",
        "assert a == b != c",
        "assert a is b is None",
        "assert a is not b is not c",
        "assert low < value == high",
        "assert ready and a == b == c",
        "assert not (a == b == c)",
        "assert all(x == y == 1 for x, y in pairs)",
        "assert (\n    first\n    == second\n    == third\n), 'message'",
    ]
    allowed = [
        "assert a == b",
        "assert 0 < value <= 10",
        "assert low <= value < high < limit",
        "assert (a == b) == c",
        "assert a == b, c == d == e",  # the message is not what the assert checks
        "ok = a == b == c",
    ]

    assert not [source for source in flagged if not _chains(source)]
    assert not [source for source in allowed if _chains(source)]


def test_no_assert_chains_an_equality() -> None:
    files = sorted(TESTS.rglob("*.py"))
    offenders = [
        f"{path.relative_to(TESTS.parent)}:{line}: {expression}"
        for path in files
        for line, expression in _chains(path.read_text(encoding="utf-8"))
    ]

    # The scan must see the tests it guards, or a moved directory turns it vacuously green.
    assert Path(__file__) in files
    assert TESTS / "unit" / "conftest.py" in files
    assert TESTS / "ha" / "conftest.py" in files
    assert not offenders, "assert with a chained equality, write one assert per pair:\n" + "\n".join(offenders)
