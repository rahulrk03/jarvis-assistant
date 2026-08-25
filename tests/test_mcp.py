"""External MCP server configuration (mcp-atlassian wiring)."""
import pytest

from runner import mcp

# Every Atlassian env var the builder might read — cleared before each test for a known slate.
_ATLAS_VARS = (
    "JARVIS_ATLASSIAN", "JIRA_URL", "JIRA_USERNAME", "JIRA_API_TOKEN", "JIRA_PERSONAL_TOKEN",
    "CONFLUENCE_URL", "CONFLUENCE_USERNAME", "CONFLUENCE_API_TOKEN", "CONFLUENCE_PERSONAL_TOKEN",
    "JIRA_PROJECTS_FILTER", "CONFLUENCE_SPACES_FILTER", "ENABLED_TOOLS", "READ_ONLY_MODE",
    "ATLASSIAN_URL", "ATLASSIAN_USERNAME", "ATLASSIAN_API_TOKEN", "ATLASSIAN_PERSONAL_TOKEN",
)


@pytest.fixture
def clean(monkeypatch):
    for v in _ATLAS_VARS:
        monkeypatch.delenv(v, raising=False)
    return monkeypatch


def test_no_config_without_creds(clean):
    assert mcp.atlassian_config() == {}
    assert mcp.configured_servers() == {}


def test_url_alone_enables_with_passthrough(clean):
    clean.setenv("JIRA_URL", "https://acme.atlassian.net")
    clean.setenv("JIRA_USERNAME", "me@acme.com")
    clean.setenv("JIRA_API_TOKEN", "tok")
    cfg = mcp.atlassian_config()
    assert "atlassian" in cfg
    srv = cfg["atlassian"]
    assert srv["command"] == "uvx" and srv["args"] == ["mcp-atlassian"]
    # Only the set vars are forwarded.
    assert srv["env"]["JIRA_URL"] == "https://acme.atlassian.net"
    assert srv["env"]["JIRA_API_TOKEN"] == "tok"
    assert "CONFLUENCE_URL" not in srv["env"]


def test_read_only_by_default(clean):
    clean.setenv("CONFLUENCE_URL", "https://acme.atlassian.net/wiki")
    cfg = mcp.atlassian_config()
    assert cfg["atlassian"]["env"]["READ_ONLY_MODE"] == "true"


def test_read_only_override_respected(clean):
    clean.setenv("JIRA_URL", "https://acme.atlassian.net")
    clean.setenv("READ_ONLY_MODE", "false")
    assert mcp.atlassian_config()["atlassian"]["env"]["READ_ONLY_MODE"] == "false"


def test_shared_creds_fan_out_to_both_products(clean):
    clean.setenv("ATLASSIAN_URL", "https://acme.atlassian.net")
    clean.setenv("ATLASSIAN_USERNAME", "me@acme.com")
    clean.setenv("ATLASSIAN_API_TOKEN", "tok")
    env = mcp.atlassian_config()["atlassian"]["env"]
    assert env["JIRA_URL"] == "https://acme.atlassian.net"
    assert env["CONFLUENCE_URL"] == "https://acme.atlassian.net/wiki"  # derived
    assert env["JIRA_USERNAME"] == env["CONFLUENCE_USERNAME"] == "me@acme.com"
    assert env["JIRA_API_TOKEN"] == env["CONFLUENCE_API_TOKEN"] == "tok"


def test_shared_url_not_double_wikified(clean):
    clean.setenv("ATLASSIAN_URL", "https://acme.atlassian.net/wiki")
    clean.setenv("ATLASSIAN_API_TOKEN", "tok")
    env = mcp.atlassian_config()["atlassian"]["env"]
    assert env["CONFLUENCE_URL"] == "https://acme.atlassian.net/wiki"  # not /wiki/wiki


def test_per_product_var_overrides_shared(clean):
    clean.setenv("ATLASSIAN_URL", "https://acme.atlassian.net")
    clean.setenv("ATLASSIAN_API_TOKEN", "shared")
    clean.setenv("JIRA_API_TOKEN", "jira-specific")          # explicit wins
    clean.setenv("CONFLUENCE_URL", "https://wiki.acme.com")  # different instance
    env = mcp.atlassian_config()["atlassian"]["env"]
    assert env["JIRA_API_TOKEN"] == "jira-specific"
    assert env["CONFLUENCE_API_TOKEN"] == "shared"           # gap still filled by shared
    assert env["CONFLUENCE_URL"] == "https://wiki.acme.com"  # not derived from base


def test_shared_personal_token_fans_out(clean):
    clean.setenv("ATLASSIAN_URL", "https://jira.acme.com")
    clean.setenv("ATLASSIAN_PERSONAL_TOKEN", "pat")
    env = mcp.atlassian_config()["atlassian"]["env"]
    assert env["JIRA_PERSONAL_TOKEN"] == env["CONFLUENCE_PERSONAL_TOKEN"] == "pat"


def test_disabled_by_flag(clean):
    clean.setenv("JIRA_URL", "https://acme.atlassian.net")
    clean.setenv("JARVIS_ATLASSIAN", "off")
    assert mcp.atlassian_config() == {}


def test_allowed_tools_for_servers(clean):
    clean.setenv("JIRA_URL", "https://acme.atlassian.net")
    servers = mcp.configured_servers()
    assert mcp.allowed_tools_for(servers) == ["mcp__atlassian"]
    assert mcp.allowed_tools_for({}) == []
