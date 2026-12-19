"""The saved admin session cookie never reaches a log line, a notification, a repair or an exception text.

The cookie of the admin session (``session_cookie.py``, ``ComexioAPI._restore_saved_session``) is as good as the admin
password while Comexio keeps the session. This scan reads every module of the integration as an AST and fails when
a name that holds it (COOKIE_NAMES, the call ``session_cookie()`` of the client and ``SessionKeeper.take``) is part of
the arguments of a logging call, ``print``, a notification, a repair creator or the text of a ``raise`` / ``assert``,
and when a function that handles it logs a traceback (``.exception(...)``, ``exc_info=``), because the traceback of
the library's ``ValueError`` / ``RuntimeError`` could name what it refused, or passes a caught exception itself (not
only its class) to a log call there, because its text could quote the value. The behaviour tests in
``test_session_reuse.py`` pin the same for the logs of every path.

Not followed: a value handed on to another function under another name, and a cookie read from the aiohttp jar by
other means. Those stay for the review of the diff.
"""

import ast
from pathlib import Path

import pytest

INTEGRATION = Path(__file__).resolve().parents[2] / "custom_components" / "comexio"
COOKIE_NAMES = frozenset({"cookie", "session_cookie", "_saved", "_pending"})
# Locals that hold the stored record only in the module of the keeper (elsewhere "saved" is a saved config).
KEEPER_MODULE = "session_cookie.py"
KEEPER_LOCALS = frozenset({"saved", "stored"})
COOKIE_CALLS = frozenset({"session_cookie", "take"})
LOG_METHODS = frozenset({"debug", "info", "warning", "warn", "error", "exception", "critical", "log", "fatal"})
PRINTING_CALLS = frozenset({"print", "async_create", "async_create_issue", "async_create_entry_issue", "add_note"})


def _carries(node: ast.AST, names: frozenset[str] = COOKIE_NAMES) -> bool:
    for sub in ast.walk(node):
        if isinstance(sub, ast.Name) and sub.id in names:
            return True
        if isinstance(sub, ast.Attribute) and sub.attr in names:
            return True
        if isinstance(sub, ast.Call) and _call_name(sub) in COOKIE_CALLS:
            return True
    return False


def _call_name(call: ast.Call) -> str:
    func = call.func
    if isinstance(func, ast.Attribute):
        return func.attr
    return func.id if isinstance(func, ast.Name) else ""


def _is_printing(call: ast.Call) -> bool:
    return _call_name(call) in LOG_METHODS | PRINTING_CALLS


def _arguments(call: ast.Call) -> list[ast.AST]:
    return [*call.args, *(keyword.value for keyword in call.keywords)]


def _findings(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names = COOKIE_NAMES | KEEPER_LOCALS if path.name == KEEPER_MODULE else COOKIE_NAMES
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _is_printing(node) and any(_carries(arg, names) for arg in _arguments(node)):
            found.append(f"{path.name}:{node.lineno} prints the saved session cookie")
        if isinstance(node, ast.Raise | ast.Assert):
            text = node.exc if isinstance(node, ast.Raise) else node.msg
            if text is not None and _carries(text, names):
                found.append(f"{path.name}:{node.lineno} puts the saved session cookie into an exception text")
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and _carries(node, names):
            found.extend(_traceback_logs(path, node))
    return found


def _bare_names(node: ast.AST) -> set[str]:
    """The names in node, except those only used as ``type(name)`` (the class of an error is no secret)."""
    if isinstance(node, ast.Call) and _call_name(node) == "type":
        return set()
    if isinstance(node, ast.Name):
        return {node.id}
    return set().union(*(_bare_names(child) for child in ast.iter_child_nodes(node)))


def _traceback_logs(path: Path, function: ast.FunctionDef | ast.AsyncFunctionDef) -> list[str]:
    """Log calls of a function that handles the cookie and print an active exception: its traceback or its text."""
    caught = {node.name for node in ast.walk(function) if isinstance(node, ast.ExceptHandler) and node.name}
    found: list[str] = []
    for node in ast.walk(function):
        if not isinstance(node, ast.Call) or _call_name(node) not in LOG_METHODS:
            continue
        if _call_name(node) == "exception" or any(keyword.arg == "exc_info" for keyword in node.keywords):
            found.append(f"{path.name}:{node.lineno} logs a traceback in {function.name}, which handles the cookie")
        elif caught & set().union(*(_bare_names(arg) for arg in _arguments(node))):
            found.append(
                f"{path.name}:{node.lineno} logs a caught error's text in {function.name}, which handles the cookie"
            )
    return found


def test_no_module_prints_the_saved_session_cookie() -> None:
    findings: list[str] = []
    for path in sorted(INTEGRATION.glob("*.py")):
        findings.extend(_findings(path))

    assert not findings, "\n".join(findings)


@pytest.mark.parametrize(
    "source",
    [
        "_LOGGER.debug('x %s', cookie)",
        "_LOGGER.warning(f'x {self._saved}')",
        "_LOGGER.debug('x %s', client.session_cookie())",
        "print(keeper.take(host, user))",
        "raise ValueError(cookie)",
        "assert ok, cookie",
        "persistent_notification.async_create(hass, cookie)",
    ],
)
def test_the_scan_finds_a_cookie_that_is_printed(source: str, tmp_path: Path) -> None:
    probe = tmp_path / "probe.py"
    probe.write_text(f"def f():\n    {source}\n", encoding="utf-8")

    assert _findings(probe)


def test_the_scan_finds_a_traceback_logged_where_the_cookie_is_handled(tmp_path: Path) -> None:
    probe = tmp_path / "probe.py"
    probe.write_text(
        "def f(cookie):\n    try:\n        use(cookie)\n    except ValueError:\n        _LOGGER.exception('x')\n",
        encoding="utf-8",
    )

    assert _findings(probe)


def test_the_scan_leaves_alone_a_log_line_that_names_only_the_error_class(tmp_path: Path) -> None:
    probe = tmp_path / "probe.py"
    probe.write_text(
        "def f(cookie):\n    try:\n        use(cookie)\n    except ValueError as err:\n"
        "        _LOGGER.debug('x %s', type(err).__name__)\n",
        encoding="utf-8",
    )

    assert not _findings(probe)


def test_the_scan_finds_a_caught_error_logged_where_the_cookie_is_handled(tmp_path: Path) -> None:
    probe = tmp_path / "probe.py"
    probe.write_text(
        "def f(cookie):\n    try:\n        use(cookie)\n    except ValueError as err:\n"
        "        _LOGGER.debug('x %s', err)\n",
        encoding="utf-8",
    )

    assert _findings(probe)
