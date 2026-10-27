import importlib

import pytest

PACKAGES = ["contracts", "data", "mcp_servers", "rag", "model", "agents", "app"]


@pytest.mark.parametrize("name", PACKAGES)
def test_package_importable(name):
    importlib.import_module(name)


def test_mcp_sdk_not_shadowed():
    # A local top-level `mcp/` package would shadow the MCP SDK. Keep servers in mcp_servers/.
    mcp = importlib.import_module("mcp")
    assert "mcp_servers" not in (mcp.__file__ or "")
    assert not (mcp.__file__ or "").replace("\\", "/").endswith("sports-edge-agents/mcp/__init__.py")
