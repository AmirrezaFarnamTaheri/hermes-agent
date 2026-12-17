"""``hermes auth`` subcommand parser."""

from __future__ import annotations

from typing import Callable


def build_auth_parser(subparsers, *, cmd_auth: Callable) -> None:
    """Attach the ``auth`` subcommand to ``subparsers``."""
    auth_parser = subparsers.add_parser("auth", help="Manage pooled provider credentials")
    auth_subparsers = auth_parser.add_subparsers(dest="auth_action")
    login = auth_subparsers.add_parser("login", help="Sign in to ChatGPT or launch Claude Code / Antigravity login")
    login.add_argument("provider", choices=("chatgpt", "openai-codex", "claude", "agy", "antigravity"))
    login.add_argument("--no-browser", action="store_true", help="Use manual login (ChatGPT or Antigravity)")
    login.add_argument("--workspace", help="Require a specific ChatGPT workspace ID during browser login")
    login.add_argument("--label", help="Display name for this ChatGPT profile, such as Work")
    accounts = auth_subparsers.add_parser("accounts", help="Inspect pooled accounts or change a routing preference")
    accounts.add_argument("operation", choices=("list", "refresh", "switch", "clear", "undo"), nargs="?", default="list")
    accounts.add_argument("provider", nargs="?")
    accounts.add_argument("account_id", nargs="?")
    accounts.add_argument("--expected", help="Current preferred ID, or none if no preference")
    auth_add = auth_subparsers.add_parser("add", help="Add a pooled credential")
    auth_add.add_argument(
        "provider", help="Provider id (for example: anthropic, openai-codex, openrouter)")
    auth_add.add_argument(
        "--type", dest="auth_type", choices=["oauth", "api-key", "api_key"],
        help="Credential type to add")
    auth_add.add_argument("--label", help="Optional display label")
    auth_add.add_argument("--workspace", help="OpenAI Codex only. Require a specific ChatGPT workspace ID")
    auth_add.add_argument(
        "--priority", type=int,
        help="Place the new credential at this priority (0 = tried first under fill_first); "
             "appends last when omitted")
    auth_add.add_argument("--api-key", help="API key value (otherwise prompted securely)")
    auth_add.add_argument(
        "--api-keys", help="Comma-, semicolon-, or newline-separated API keys to add in batch")
    auth_add.add_argument(
        "--weight", type=int, help="Load-balancing weight for weighted/health-aware strategies (1-100, default 1)")
    auth_add.add_argument(
        "--quota-group", help="Shared org/account quota group name (siblings share cooldowns, leases, limits)")
    auth_add.add_argument("--portal-url", help="Nous portal base URL")
    auth_add.add_argument("--inference-url", help="Nous inference base URL")
    auth_add.add_argument("--client-id", help="OAuth client id")
    auth_add.add_argument("--scope", help="OAuth scope override")
    auth_add.add_argument(
        "--no-browser", action="store_true", help="Do not auto-open a browser for OAuth login")
    auth_add.add_argument(
        "--browser", action="store_true",
        help="openai-codex only: sign in with the browser authorization-code (PKCE) flow on "
             "http://localhost:1455/auth/callback instead of the default device-code flow; falls back "
             "to device code when that port is busy (config: auth.codex_login_flow)")
    auth_add.add_argument(
        "--force-consent", action="store_true",
        help="Force the OAuth consent prompt to issue a fresh refresh token")
    auth_add.add_argument("--timeout", type=float, help="OAuth/network timeout in seconds")
    auth_add.add_argument(
        "--insecure", action="store_true", help="Disable TLS verification for OAuth login")
    auth_add.add_argument("--ca-bundle", help="Custom CA bundle for OAuth login")
    auth_list = auth_subparsers.add_parser("list", help="List pooled credentials")
    auth_list.add_argument("provider", nargs="?", help="Optional provider filter")
    auth_remove = auth_subparsers.add_parser(
        "remove", help="Remove a pooled credential by index, id, or label")
    auth_remove.add_argument("provider", help="Provider id")
    auth_remove.add_argument("target", help="Credential index, entry id, or exact label")
    auth_reset = auth_subparsers.add_parser(
        "reset", help="Clear exhaustion status for a provider's credentials (all, or one target)")
    auth_reset.add_argument("provider", help="Provider id")
    auth_reset.add_argument(
        "target", nargs="?",
        help="Optional credential index, entry id, or exact label; clears every credential when omitted")
    auth_priority = auth_subparsers.add_parser(
        "priority", help="Move a pooled credential to a priority (0 = tried first under fill_first)")
    auth_priority.add_argument("provider", help="Provider id")
    auth_priority.add_argument("target", help="Credential index, entry id, or exact label")
    auth_priority.add_argument("priority", type=int, help="New priority; others are renumbered")
    auth_refresh = auth_subparsers.add_parser(
        "refresh", help="Refresh a pooled OAuth credential's tokens and clear its cooldown")
    auth_refresh.add_argument("provider", help="Provider id")
    auth_refresh.add_argument(
        "target", nargs="?",
        help="Credential index, entry id, or exact label (required when the pool holds more than one)")
    auth_status = auth_subparsers.add_parser("status", help="Show auth status for a provider")
    auth_status.add_argument("provider", help="Provider id")
    auth_logout = auth_subparsers.add_parser(
        "logout", help="Log out a provider and clear stored auth state")
    auth_logout.add_argument("provider", help="Provider id")
    auth_logout.add_argument("--sub", help="Target account subject ID (for multi-account providers)")
    auth_disconnect = auth_subparsers.add_parser(
        "disconnect", help="Revoke provider account access and clear local credentials")
    auth_disconnect.add_argument("provider", help="Provider id")
    auth_disconnect.add_argument("--sub", help="Target account subject ID (for multi-account providers)")
    auth_upgrade = auth_subparsers.add_parser(
        "upgrade", help="Sign in with a Nous account, keeping your connectors")
    auth_upgrade.add_argument(
        "--no-browser", action="store_true", help="Do not auto-open a browser for sign-in")
    auth_upgrade.add_argument("--timeout", type=float, help="Network timeout in seconds")
    auth_strategy = auth_subparsers.add_parser(
        "strategy", help="View or set a provider's credential rotation/load-balancing strategy")
    auth_strategy.add_argument("provider", help="Provider id")
    auth_strategy.add_argument(
        "strategy", nargs="?",
        help="fill_first | round_robin | least_used | random | weighted_round_robin | health_aware | least_inflight")
    auth_weight = auth_subparsers.add_parser(
        "weight", help="Set a pooled credential's load-balancing weight (1-100)")
    auth_weight.add_argument("provider", help="Provider id")
    auth_weight.add_argument("target", help="Credential index, entry id, or exact label")
    auth_weight.add_argument("weight", type=int, help="Weight in range 1..100")
    auth_health = auth_subparsers.add_parser(
        "health", help="Show credential health score, circuit state, latency, and load metrics")
    auth_health.add_argument("provider", nargs="?", help="Optional provider filter")
    auth_health.add_argument("--json", action="store_true", help="Output JSON report")
    auth_probe = auth_subparsers.add_parser(
        "probe", help="Check local readiness of pooled credentials (no upstream API calls)")
    auth_probe.add_argument("provider", help="Provider id")
    auth_probe.add_argument("target", nargs="?", help="Optional credential index, entry id, or exact label")
    auth_limits = auth_subparsers.add_parser(
        "limits", help="Configure quota group and RPM/TPM/daily budget admission limits")
    auth_limits.add_argument("provider", help="Provider id")
    auth_limits.add_argument("target", help="Credential index, entry id, or exact label")
    auth_limits.add_argument("--quota-group", help="Shared org/account quota group name (blank clears)")
    auth_limits.add_argument("--rpm", type=int, help="Max requests per minute (<=0 clears)")
    auth_limits.add_argument("--tpm", type=int, help="Max tokens per minute (<=0 clears)")
    auth_limits.add_argument(
        "--daily-budget", type=float, dest="daily_budget", help="Daily UTC USD spend budget (<=0 clears)")
    auth_limits.add_argument("--clear", action="store_true", help="Clear all configured limits and quota group")
    auth_parser.set_defaults(func=cmd_auth)
