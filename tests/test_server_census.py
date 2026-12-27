"""Every place in onedoor/ that can open a listening port, counted by reading the source.

Each process that serves HTTP refuses a non-loopback bind before it listens. A new way to
serve -- a function calling ``uvicorn.run``, a ``uvicorn.Server``, or a server module from
the standard library or elsewhere -- would not have that refusal unless someone added it.
These tests fail when one appears, so it is looked at, given the refusal, and added to the
lists below on purpose.

The census reads every ``.py`` file under ``onedoor/`` with ``ast``; nothing is imported or
run. It follows ``import uvicorn as x`` and ``from uvicorn import run as y``. A server
reached only through ``importlib`` or ``getattr`` with a computed name is outside what it
can see.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

PACKAGE = Path(__file__).resolve().parents[1] / "onedoor"

UVICORN_RUN_CALLERS = {
    "onedoor.mcp.http_transport.run",
    "onedoor.ui._service_entry.main",
    "onedoor.ui._ux_entry.main",
}
"""The functions that call ``uvicorn.run`` today. Each refuses a non-loopback bind first."""

UVICORN_SERVER_USERS: set[str] = set()
"""The functions that use ``uvicorn.Server`` today: none."""

SERVER_MODULES = ("http.server", "socketserver", "wsgiref", "hypercorn", "aiohttp.web")
"""Other ways to listen on a port. A module importing any of them is counted."""

SERVER_MODULE_IMPORTERS: set[str] = set()
"""The modules in onedoor/ that import one of ``SERVER_MODULES`` today: none."""


def _module_name(path: Path) -> str:
    parts = list(path.relative_to(PACKAGE.parent).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _is_server_module(name: str) -> bool:
    return any(name == m or name.startswith(m + ".") for m in SERVER_MODULES)


class _Census(ast.NodeVisitor):
    """One file's uses of ``uvicorn.run``, ``uvicorn.Server`` and the server modules."""

    def __init__(self, module: str, path: Path) -> None:
        self.module = module
        self.path = path
        self.scope: list[str] = []
        self.uvicorn_names: set[str] = set()  # names bound to the uvicorn module
        self.run_names: set[str] = set()  # names bound to uvicorn.run
        self.server_names: set[str] = set()  # names bound to uvicorn.Server
        self.run_callers: dict[str, str] = {}
        self.server_users: dict[str, str] = {}
        self.server_imports: list[str] = []

    def _where(self, node: ast.AST) -> tuple[str, str]:
        qualname = ".".join([self.module, *self.scope]) if self.scope else self.module
        where = self.path.relative_to(PACKAGE.parent).as_posix()
        return qualname, f"{where}:{getattr(node, 'lineno', 0)}"

    def _scoped(self, node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef) -> None:
        self.scope.append(node.name)
        self.generic_visit(node)
        self.scope.pop()

    visit_FunctionDef = _scoped
    visit_AsyncFunctionDef = _scoped
    visit_ClassDef = _scoped

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            if alias.name == "uvicorn":
                self.uvicorn_names.add(alias.asname or "uvicorn")
            if _is_server_module(alias.name):
                self.server_imports.append(f"{self._where(node)[1]} import {alias.name}")
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        base = node.module or ""
        for alias in node.names:
            full = f"{base}.{alias.name}" if base else alias.name
            if base == "uvicorn" and alias.name == "run":
                self.run_names.add(alias.asname or "run")
            if base == "uvicorn" and alias.name == "Server":
                self.server_names.add(alias.asname or "Server")
            if _is_server_module(base) or _is_server_module(full):
                self.server_imports.append(
                    f"{self._where(node)[1]} from {base} import {alias.name}"
                )
        self.generic_visit(node)

    def _is_uvicorn_attr(self, node: ast.AST, attr: str) -> bool:
        return (
            isinstance(node, ast.Attribute)
            and node.attr == attr
            and isinstance(node.value, ast.Name)
            and node.value.id in self.uvicorn_names
        )

    def visit_Call(self, node: ast.Call) -> None:
        func = node.func
        if self._is_uvicorn_attr(func, "run") or (
            isinstance(func, ast.Name) and func.id in self.run_names
        ):
            qualname, where = self._where(node)
            self.run_callers[qualname] = where
        self.generic_visit(node)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if self._is_uvicorn_attr(node, "Server"):
            qualname, where = self._where(node)
            self.server_users[qualname] = where
        self.generic_visit(node)

    def visit_Name(self, node: ast.Name) -> None:
        if node.id in self.server_names and isinstance(node.ctx, ast.Load):
            qualname, where = self._where(node)
            self.server_users[qualname] = where
        self.generic_visit(node)


def _census() -> list[_Census]:
    found = []
    for path in sorted(PACKAGE.rglob("*.py")):
        census = _Census(_module_name(path), path)
        # Two passes: the first collects every import, wherever it sits in the file, so a
        # call above a function-local import is still recognised in the second.
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        census.visit(tree)
        census.run_callers.clear()
        census.server_users.clear()
        census.server_imports.clear()
        census.scope.clear()
        census.visit(tree)
        found.append(census)
    return found


@pytest.fixture(scope="module")
def census() -> list[_Census]:
    return _census()


def test_the_census_reads_the_package(census: list[_Census]) -> None:
    """Guards the census itself: an empty walk would pass every test below."""
    modules = {c.module for c in census}
    assert "onedoor.ui._ux_entry" in modules and "onedoor.studio.server" in modules


def test_only_the_known_functions_call_uvicorn_run(census: list[_Census]) -> None:
    found = {name: where for c in census for name, where in c.run_callers.items()}
    new = {name: found[name] for name in sorted(set(found) - UVICORN_RUN_CALLERS)}
    gone = sorted(UVICORN_RUN_CALLERS - set(found))
    assert not new and not gone, (
        f"the functions in onedoor/ that call uvicorn.run changed: new {new}, gone {gone}. "
        "Each one opens a port; a new one must refuse a non-loopback bind before it "
        "listens, as the known three do, and be added to UVICORN_RUN_CALLERS on purpose."
    )


def test_nothing_uses_uvicorn_server(census: list[_Census]) -> None:
    found = {name: where for c in census for name, where in c.server_users.items()}
    new = {name: found[name] for name in sorted(set(found) - UVICORN_SERVER_USERS)}
    gone = sorted(UVICORN_SERVER_USERS - set(found))
    assert not new and not gone, (
        f"the functions in onedoor/ that use uvicorn.Server changed: new {new}, gone {gone}. "
        "A uvicorn.Server opens a port without uvicorn.run; it must refuse a non-loopback "
        "bind before it listens, and be added to UVICORN_SERVER_USERS on purpose."
    )


def test_no_other_server_module_is_imported(census: list[_Census]) -> None:
    found = {c.module: c.server_imports for c in census if c.server_imports}
    new = {name: found[name] for name in sorted(set(found) - SERVER_MODULE_IMPORTERS)}
    gone = sorted(SERVER_MODULE_IMPORTERS - set(found))
    assert not new and not gone, (
        f"the modules in onedoor/ that import a server module {SERVER_MODULES} changed: "
        f"new {new}, gone {gone}. Each can open a port; it must refuse a non-loopback "
        "bind before it listens, and be added to SERVER_MODULE_IMPORTERS on purpose."
    )
