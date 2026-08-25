"""External MCP tool servers wired into Jarvis.

Optional Model Context Protocol servers that give a skill extra tools (e.g. Jira/Confluence via
``mcp-atlassian``). Each builder returns a ``{name: config}`` dict that is **empty when the
integration isn't configured**, so MCP is a pure no-op without credentials — Jarvis runs exactly
as before until you set the relevant env vars. Configured servers are attached to the personal
``assistant`` skill (see ``chat.setup_for``); the safety gate treats their tools like any other
read tool, and a read-only default keeps them safe out of the box.

mcp-atlassian reads its own configuration from the environment, so we pass through the Atlassian
env vars that are set. Set them in ``.env`` (see ``.env.example``):

  Cloud:        JIRA_URL + JIRA_USERNAME + JIRA_API_TOKEN
                CONFLUENCE_URL + CONFLUENCE_USERNAME + CONFLUENCE_API_TOKEN
  Server/DC:    JIRA_URL + JIRA_PERSONAL_TOKEN  /  CONFLUENCE_URL + CONFLUENCE_PERSONAL_TOKEN

Convenience: on Cloud the token + email are identical for both products, so you can set them ONCE
as shared ``ATLASSIAN_*`` vars and Jarvis fans them out to Jira and Confluence (deriving the
Confluence URL as ``<base>/wiki``). Per-product vars always win, so you can still split instances
or use different credentials when you need to. Disable everything with ``JARVIS_ATLASSIAN=off``.
"""
from __future__ import annotations

import os

# The env vars mcp-atlassian understands; whichever are present are forwarded to the subprocess.
_ATLASSIAN_ENV = (
    # Cloud (URL + email + API token) and Server/DC (URL + personal access token).
    "JIRA_URL", "JIRA_USERNAME", "JIRA_API_TOKEN", "JIRA_PERSONAL_TOKEN",
    "CONFLUENCE_URL", "CONFLUENCE_USERNAME", "CONFLUENCE_API_TOKEN", "CONFLUENCE_PERSONAL_TOKEN",
    # Scoping / behaviour knobs (all optional).
    "JIRA_PROJECTS_FILTER", "CONFLUENCE_SPACES_FILTER", "ENABLED_TOOLS",
    "READ_ONLY_MODE", "JIRA_SSL_VERIFY", "CONFLUENCE_SSL_VERIFY", "MCP_VERBOSE",
    # OAuth 2.0 (Cloud / DC) — advanced.
    "ATLASSIAN_OAUTH_CLIENT_ID", "ATLASSIAN_OAUTH_CLIENT_SECRET", "ATLASSIAN_OAUTH_REDIRECT_URI",
    "ATLASSIAN_OAUTH_SCOPE", "ATLASSIAN_OAUTH_CLOUD_ID",
)


def _off(name: str) -> bool:
    return os.environ.get(name, "on").strip().lower() in ("0", "off", "false", "no")


def _resolve_atlassian_env() -> dict[str, str]:
    """Build the per-product env mcp-atlassian wants, deriving it from shared ``ATLASSIAN_*`` vars
    when set so the operator can configure Cloud once instead of repeating token/email twice.

    Precedence: an explicit per-product var (``JIRA_URL``, ``CONFLUENCE_API_TOKEN``, …) always wins;
    the shared ``ATLASSIAN_URL`` / ``ATLASSIAN_USERNAME`` / ``ATLASSIAN_API_TOKEN`` /
    ``ATLASSIAN_PERSONAL_TOKEN`` only fill the gaps. Confluence's URL is derived as ``<base>/wiki``
    (the Atlassian Cloud convention) unless the base already ends in ``/wiki``.
    """
    env = {k: os.environ[k] for k in _ATLASSIAN_ENV if os.environ.get(k)}

    base = os.environ.get("ATLASSIAN_URL", "").strip().rstrip("/")
    user = os.environ.get("ATLASSIAN_USERNAME")
    api_token = os.environ.get("ATLASSIAN_API_TOKEN")
    pat = os.environ.get("ATLASSIAN_PERSONAL_TOKEN")

    if base:
        env.setdefault("JIRA_URL", base)
        wiki = base if base.endswith("/wiki") else f"{base}/wiki"
        env.setdefault("CONFLUENCE_URL", wiki)
    if user:
        env.setdefault("JIRA_USERNAME", user)
        env.setdefault("CONFLUENCE_USERNAME", user)
    if api_token:
        env.setdefault("JIRA_API_TOKEN", api_token)
        env.setdefault("CONFLUENCE_API_TOKEN", api_token)
    if pat:
        env.setdefault("JIRA_PERSONAL_TOKEN", pat)
        env.setdefault("CONFLUENCE_PERSONAL_TOKEN", pat)
    return env


def atlassian_config() -> dict:
    """The ``mcp-atlassian`` (Jira/Confluence) stdio server, or ``{}`` when it isn't configured.

    "Configured" means at least one product URL is set (``JIRA_URL`` or ``CONFLUENCE_URL``) and the
    integration isn't disabled via ``JARVIS_ATLASSIAN=off``. Runs via ``uvx mcp-atlassian`` (no
    Docker required). Defaults to **read-only** unless ``READ_ONLY_MODE`` is set explicitly — Jarvis
    is read-only-by-default everywhere else too; set ``READ_ONLY_MODE=false`` to allow Jira/Confluence
    writes (creating issues, editing pages)."""
    if _off("JARVIS_ATLASSIAN"):
        return {}
    env = _resolve_atlassian_env()
    if not (env.get("JIRA_URL") or env.get("CONFLUENCE_URL")):
        return {}
    env.setdefault("READ_ONLY_MODE", "true")  # safe default, consistent with the rest of Jarvis
    return {"atlassian": {"command": "uvx", "args": ["mcp-atlassian"], "env": env}}


def configured_servers() -> dict:
    """All MCP servers that are currently configured (empty dict when none)."""
    servers: dict = {}
    servers.update(atlassian_config())
    return servers


def allowed_tools_for(servers: dict) -> list[str]:
    """Allowlist entries that expose every tool of each server (``mcp__<name>``)."""
    return [f"mcp__{name}" for name in servers]


_ATLASSIAN_TOOL_NOTE = """\
--- TOOLS: Atlassian (Jira & Confluence) via MCP ---
You have `mcp__atlassian__*` tools connected to the operator's Atlassian instance — use them to
search/read Jira issues and Confluence pages (and create/update them only if writes are enabled).
Reach for these whenever the operator asks about Jira or Confluence; prefer them over the web for
anything in their instance. These are ADDITIVE — they do not change this skill's other rules
(read-only DB, path confinement, PR gating still apply exactly as before)."""


def tool_note(servers: dict) -> str:
    """A short system-prompt note telling the model which external MCP tools it has. Empty when no
    servers are configured, so a skill's prompt is unchanged without integrations."""
    return _ATLASSIAN_TOOL_NOTE if "atlassian" in servers else ""
