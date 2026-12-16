"""``hermes computer-use`` subcommand parser."""

from __future__ import annotations

import json
import re
import sys

from hermes_cli.subcommands._shared import add_json_flag


def _app_name(value: str) -> str:
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_+-]{0,79}", value):
        raise ValueError("Expected an application command name")
    return value


def _cu_routes(args) -> int:
    """Report local candidates without running application binaries or accessing a browser."""
    from hermes_cli.browser_runtime import chromium_executable
    from hermes_cli.config import load_config
    from hermes_platform.resolver import locate_command
    from plugins.computer_use import configured_backend_name
    from tools.browser_use_cli import browser_exec_available

    commands = (args.app, f"cli-anything-{args.app}")
    found = [name for name in commands if locate_command(name).command]
    config = load_config()
    profile = bool((config.get("browser") or {}).get("use_real_profile"))
    report = {
        "commands_on_path": found,
        "browser_harness": browser_exec_available(),
        "local_chromium": bool(chromium_executable()),
        "real_profile_configured": profile,
        "desktop_backend": configured_backend_name(),
    }
    if args.voice:
        from speech.voice.live_engines import resolve_voice_live_status

        voice = resolve_voice_live_status(config.get("voice") or {})
        report["voice_mode"] = voice["mode"]
        report["live_voice_available"] = voice["available"]
    if args.json:
        print(json.dumps(report))
    else:
        print("Commands found on PATH:", ", ".join(found) or "none")
        print("Browser harness:", "installed" if report["browser_harness"] else "missing")
        print("Local Chromium:", "found" if report["local_chromium"] else "not found")
        print("Real browser profile configured:", "yes" if profile else "no")
        print("Desktop backend:", report["desktop_backend"])
        if args.voice:
            print("Voice mode:", report["voice_mode"])
            print("Realtime voice:", "available" if report["live_voice_available"] else "not active")
            print("Check microphone and speaker settings with /voice status in chat.")
        print("Discovery only. Verify commands and permissions before use.")
    return 0


def _exit_if_plugin_backend(*, doctor: bool = False) -> None:
    """cua-driver checks do not apply when ``computer_use.backend`` selects another backend: report it
    (running its own ``doctor()`` when asked and it ships one) and exit; return for the built-in."""
    from plugins.computer_use import DEFAULT_BACKEND, configured_backend_name, get_active_provider
    if configured_backend_name() == DEFAULT_BACKEND:
        return
    try:
        provider = get_active_provider()
    except LookupError as e:
        print(f"Computer Use: {e}")
        sys.exit(2)
    if doctor and (rc := provider.doctor()) is not None:
        sys.exit(rc)
    ok = provider.is_available()
    print(f"Computer Use backend: {provider.name} ({provider.display_name}) — "
          f"{'available' if ok else 'not available'}. cua-driver checks do not apply to this backend.")
    sys.exit(0 if ok else 1)


def _cu_install(args) -> int:
    from hermes_cli.tools_config_cua import install_cua_driver
    return 0 if install_cua_driver(upgrade=bool(getattr(args, "upgrade", False))) else 1


def _cu_status(args) -> int:
    _exit_if_plugin_backend()
    import os as _os
    from hermes_cli.tools_config_cua import _cua_driver_contract_status, _cua_version_summary
    from tools.computer_use.cua_backend_driver import resolve_cua_driver_cmd

    path = resolve_cua_driver_cmd()
    override = _os.environ.get("HERMES_CUA_DRIVER_CMD", "").strip()
    if not path:
        print("cua-driver: not installed")
        print("  Run: hermes computer-use install")
        return 1
    contract = _cua_driver_contract_status(path)
    version = _cua_version_summary(contract.get("version") or "")
    # Name the override here too. Without it the operator is told to repair an
    # install that `hermes computer-use install` will (correctly) refuse to touch,
    # with nothing pointing at the env var that actually selected the binary.
    origin = " [custom binary from HERMES_CUA_DRIVER_CMD]" if override else ""
    print(f"cua-driver: installed at {path}{origin}" + (f" ({version})" if version else ""))
    if not contract.get("ready"):
        print("  ⚠ Repair required: " + (contract.get("reason") or "runtime contract is incomplete"))
        if override:
            print(
                "    Update the binary selected by HERMES_CUA_DRIVER_CMD, or unset "
                "the override and run: hermes computer-use install --upgrade")
        else:
            print("    Run: hermes computer-use install")
        return 1
    rc = 0
    if sys.platform == "linux":  # hand-written daemon units: dead `serve` is invisible to the binary contract (#114748)
        from tools.computer_use.cua_backend import cua_daemon_listening
        from tools.computer_use.doctor import cua_daemon_units
        for _kind, unit, _target, serve, socket in cua_daemon_units():
            if serve and cua_daemon_listening(path, socket) is False:
                print(f"  ✗ Daemon unit {unit}: no `cua-driver serve` is listening on {socket or 'the default socket'}")
                print(f"    Check: systemctl --user status {unit}  (reinstalling the driver does not start it)")
                rc = 1
    print("  ✓ Runtime contract ready (externally managed)." if override
          else "  ✓ Runtime contract ready (Hermes PM pin).")
    return rc


def _cu_doctor(args) -> None:
    _exit_if_plugin_backend(doctor=True)
    from tools.computer_use.doctor import run_doctor
    sys.exit(run_doctor(
        include=list(getattr(args, "include", []) or []),
        skip=list(getattr(args, "skip", []) or []),
        json_output=bool(getattr(args, "json", False))))


def _cu_perms_status(args) -> None:
    if not getattr(args, "json", False):  # --json: computer_use_status() reports the selected backend itself
        _exit_if_plugin_backend()
    import json as _json
    from tools.computer_use.permissions import TCC_FIELDS, computer_use_status, stale_tcc_grant_hint
    st = computer_use_status()
    if bool(getattr(args, "json", False)):
        print(_json.dumps(st, indent=2, sort_keys=True))
        sys.exit(0 if st["ready"] else 1)
    if not st["platform_supported"]:
        print(f"Computer Use is not supported on {st['platform']}.")
        sys.exit(1)
    if not st["installed"]:
        print("cua-driver: not installed. Run: hermes computer-use install")
        sys.exit(1)
    glyph = lambda v: "✅" if v is True else ("❌" if v is False else "•")
    print(f"cua-driver: {st['version'] or 'installed'} ({st['platform']})")
    if st["can_grant"]:  # macOS TCC permissions
        print(f"  {glyph(st['accessibility'])} Accessibility")
        print(f"  {glyph(st['screen_recording'])} Screen Recording")
        if not st["ready"]:
            print("  Grant: hermes computer-use permissions grant")
            if hint := stale_tcc_grant_hint(*(f for f in TCC_FIELDS if st[f] is False)):
                print(f"  {hint}")
    else:  # no TCC model — readiness is driver health
        print(f"  {glyph(st['ready'])} driver health (no permission toggles on {st['platform']})")
    for c in st["checks"]:
        if c["status"] != "ok":
            print(f"  ⚠ {c['label']}: {c['message']}")
    if st["error"]:
        print(f"  ⚠ {st['error']}")
    sys.exit(0 if st["ready"] else 1)


def _cu_perms_grant(args) -> None:
    _exit_if_plugin_backend()
    from tools.computer_use.permissions import request_permissions_grant
    sys.exit(request_permissions_grant())


def build_computer_use_parser(subparsers) -> None:
    """Attach the ``computer-use`` subcommand to ``subparsers``."""
    computer_use_parser = subparsers.add_parser(
        "computer-use", help="Manage the Computer Use (cua-driver) backend (macOS/Windows/Linux)",
        description="Install or check the cua-driver binary used by the\n"
            "`computer_use` toolset. Supported on macOS, Windows, and\n"
            "Linux.\n\n"
            "Use `hermes computer-use install` to prepare the pinned\n"
            "cua-driver package and host integration. This is equivalent to the\n"
            "post-setup hook that `hermes tools` runs when you first\n"
            "enable the Computer Use toolset, and is a stable target\n"
            "for re-running the install if it didn't fire (e.g. when\n"
            "toggling the toolset on a returning-user setup).\n\n"
            "Use `hermes computer-use doctor` to run cua-driver's\n"
            "`health_report` MCP tool and surface its check matrix\n"
            "(TCC, bundle identity, version, platform support, ...)\n"
            "in human-readable form.")
    computer_use_sub = computer_use_parser.add_subparsers(dest="computer_use_action")
    routes = computer_use_sub.add_parser("routes", help="Check local automation options without opening an app")
    routes.add_argument("app", type=_app_name, help="Application command name, e.g. blender")
    routes.add_argument("--voice", action="store_true", help="Resolve this profile's live voice mode without recording")
    add_json_flag(routes, "Print availability as JSON")

    computer_use_install = computer_use_sub.add_parser(
        "install", help="Install or repair the cua-driver binary (macOS/Windows/Linux)")
    computer_use_install.add_argument(
        "--upgrade", action="store_true",
        help="Reconcile cua-driver with Hermes' pinned PM package and repair host setup.")
    computer_use_sub.add_parser("status", help="Check the selected cua-driver and its runtime contract")
    computer_use_doctor = computer_use_sub.add_parser(
        "doctor", help="Run cua-driver `health_report` and surface the check matrix",
        description="Drive cua-driver's stable `health_report` MCP tool and render\n"
            "its check matrix (TCC permissions, bundle identity, version,\n"
            "platform support, screenshot probe, …) as human-readable\n"
            "output. cua-driver owns the health model; this command stays\n"
            "thin so new checks added upstream surface here without code\n"
            "changes. Exits 0 when overall=ok, 1 when degraded/failed, 2\n"
            "when the binary is missing or unreachable.")
    computer_use_doctor.add_argument(
        "--include", action="append", default=[], metavar="CHECK",
        help="Run only the listed checks. Repeat for multiple "
            "(e.g. --include tcc_accessibility --include bundle_identity). "
            "Unknown names are reported by cua-driver.")
    computer_use_doctor.add_argument(
        "--skip", action="append", default=[], metavar="CHECK",
        help="Skip the listed checks. Repeat for multiple. Wins over --include.")
    add_json_flag(computer_use_doctor,
                  "Emit the raw structured payload as JSON (same shape as `tools/call`).")
    computer_use_perms = computer_use_sub.add_parser(
        "permissions", help="Check or grant macOS Accessibility + Screen Recording (macOS)",
        description="Computer Use drives the Mac through cua-driver, whose TCC grants\n"
            "attach to cua-driver's own identity (com.trycua.driver) — not the\n"
            "terminal or the Hermes app. `status` reports the driver's grant\n"
            "state; `grant` launches CuaDriver via LaunchServices so the macOS\n"
            "permission dialog is attributed to the process that does the work.")
    computer_use_perms_sub = computer_use_perms.add_subparsers(dest="computer_use_perms_action")
    computer_use_perms_status = computer_use_perms_sub.add_parser(
        "status", help="Report Accessibility + Screen Recording grant state (read-only)")
    add_json_flag(computer_use_perms_status, "Emit the normalized permission payload as JSON.")
    computer_use_perms_sub.add_parser(
        "grant", help="Request the grants (opens the dialog attributed to CuaDriver)")
    _perms_actions = {"grant": _cu_perms_grant, "status": _cu_perms_status}

    from hermes_cli.subcommands.computer_use_screen import build_screen_parser
    build_screen_parser(computer_use_sub, add_json_flag)

    def _cu_screen(args):
        return args.screen_func(args)

    def _cu_permissions(args):
        handler = _perms_actions.get(getattr(args, "computer_use_perms_action", None))
        if handler is not None:
            return handler(args)
        computer_use_perms.print_help()

    _actions = {"routes": _cu_routes, "install": _cu_install, "status": _cu_status, "doctor": _cu_doctor,
                "permissions": _cu_permissions, "screen": _cu_screen}

    def cmd_computer_use(args):
        handler = _actions.get(getattr(args, "computer_use_action", None))
        if handler is not None:
            return handler(args)
        computer_use_parser.print_help()  # no subcommand → help

    computer_use_parser.set_defaults(func=cmd_computer_use)
