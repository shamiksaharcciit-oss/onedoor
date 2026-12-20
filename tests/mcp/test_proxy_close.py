"""A proxy closes what it opened: after close(), its downstream server has exited and its
store's connection is closed; `with` does the same, and closing twice is harmless."""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest

from onedoor.mcp.proxy import Proxy

ROOT = Path(__file__).parent.parent.parent
DEMO = f'"{sys.executable}" -m onedoor.mcp.demo_server'
POLICIES = ROOT / "config" / "mcp_policies.yaml"


def _assert_closed(proxy: Proxy) -> None:
    assert proxy.down.proc.poll() is not None, "the downstream server is still running"
    with pytest.raises(sqlite3.ProgrammingError):
        proxy.conn.execute("SELECT 1")


def test_close_ends_the_downstream_server_and_the_store_connection(tmp_path: Path) -> None:
    proxy = Proxy(DEMO, POLICIES, str(tmp_path / "proxy.db"))
    assert proxy.down.proc.poll() is None
    proxy.close()
    _assert_closed(proxy)


def test_with_closes_on_exit(tmp_path: Path) -> None:
    with Proxy(DEMO, POLICIES, str(tmp_path / "proxy.db")) as proxy:
        assert proxy.down.proc.poll() is None
    _assert_closed(proxy)


def test_closing_twice_is_harmless(tmp_path: Path) -> None:
    proxy = Proxy(DEMO, POLICIES, str(tmp_path / "proxy.db"))
    proxy.close()
    proxy.close()
    _assert_closed(proxy)
