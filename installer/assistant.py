"""Standalone EP setup application. No credentials in arguments, reports or logs."""

from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

import ep_client_setup as setup

VERSION = "2026.10.22.6"
BASE = "https://mac-studio-1.tail4c5057.ts.net:8449"
SUPPORTED = ("claude-code", "claude-desktop", "codex")
_original_install = setup.install
_original_entry = setup.entry


def assets():
    return Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))


def storage():
    if sys.platform == "win32":
        return Path(os.environ["LOCALAPPDATA"]) / "EvoPRISM" / "Setup"
    return Path.home() / "Library/Application Support/EvoPRISM/Setup"


def detect():
    found = set(setup.discover()["clients"]) & set(SUPPORTED)
    if sys.platform == "darwin":
        for client, name in [("claude-desktop", "Claude.app"), ("codex", "Codex.app")]:
            if any(
                (p / name).exists() for p in (Path("/Applications"), Path.home() / "Applications")
            ):
                found.add(client)
    elif sys.platform == "win32":
        local = Path(os.environ["LOCALAPPDATA"])
        if any((local / p).exists() for p in ("AnthropicClaude", "Programs/Claude", "Claude")):
            found.add("claude-desktop")
        menus = [
            Path(os.environ["APPDATA"]) / "Microsoft/Windows/Start Menu/Programs",
            Path(os.environ.get("PROGRAMDATA", "C:/ProgramData"))
            / "Microsoft/Windows/Start Menu/Programs",
        ]
        for client, prefix in [("claude-desktop", "Claude"), ("codex", "Codex")]:
            if any(any(p.rglob(prefix + "*.lnk")) for p in menus if p.exists()):
                found.add(client)
    return [c for c in SUPPORTED if c in found]


def safe_report(value):
    # Defense in depth: do not retain even allowlisted server identity strings.
    value = dict(value)
    value.pop("identity", None)
    target = storage() / "diagnostics.json"
    setup.checked_read(target)
    setup.atomic(target, json.dumps(value, ensure_ascii=False).encode())
    return target


def validate_runtime_tree(root):
    if root.is_symlink() or getattr(root, "is_junction", lambda: False)():
        raise setup.SetupError("SYMLINK_RUNTIME_REFUSED")
    resolved = root.resolve()
    for path in root.rglob("*"):
        if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
            if not path.resolve().is_relative_to(resolved):
                raise setup.SetupError("SYMLINK_RUNTIME_REFUSED")


def configure_tls():
    ca = assets() / "public-ca.pem"
    if not ca.is_file():
        raise setup.SetupError("TRUST_BUNDLE_MISSING")
    setup.secure_origin(BASE)
    setup.TLS_CA_FILE = ca


def ensure_runtime():
    """Persist the bundled bridge outside Downloads so deleting the ZIP is harmless."""
    target = storage() / VERSION
    if target.is_symlink() or any(p.is_symlink() for p in target.parents):
        raise setup.SetupError("SYMLINK_RUNTIME_REFUSED")
    if sys.platform == "darwin" and getattr(sys, "frozen", False):
        source = Path(sys.executable).resolve().parents[2]
        dest = target / "EP Setup.app"
        if source != dest and not dest.exists():
            target.mkdir(parents=True, exist_ok=True)
            temporary = target / "EP Setup.partial.app"
            if temporary.exists():
                shutil.rmtree(temporary)
            shutil.copytree(source, temporary, symlinks=True)
            temporary.rename(dest)
        validate_runtime_tree(dest)
        executable = dest / "Contents/MacOS/EP Setup"
        if not executable.exists():
            raise setup.SetupError("RUNTIME_MISSING")
        return [str(executable), "--bridge"]
    if sys.platform == "win32":
        source = Path(__file__).resolve().parent.parent
        if source != target and not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            temporary = target.with_name(VERSION + ".partial")
            if temporary.exists():
                shutil.rmtree(temporary)
            shutil.copytree(source, temporary)
            temporary.rename(target)
        validate_runtime_tree(target)
        python = target / "runtime/python.exe"
        script = target / "app/assistant.py"
        if not python.exists() or not script.exists():
            raise setup.SetupError("RUNTIME_MISSING")
        return [str(python), str(script), "--bridge"]
    raise setup.SetupError("PACKAGED_APP_REQUIRED")


def desktop_entry(base, key):
    command = ensure_runtime()
    return {
        "command": command[0],
        "args": command[1:],
        "env": {"EP_AUTHORIZATION": "Bearer " + key},
    }


def native_entry(client, base, key):
    setup.secure_origin(base)
    # All clients use the bundled TLS bridge; no system-wide CA installation.
    if client not in SUPPORTED:
        raise setup.SetupError("UNSUPPORTED_CLIENT")
    result = desktop_entry(base, key)
    if client == "claude-code":
        result["type"] = "stdio"
    return result


def install_all(_client, base, key, _report):
    clients = detect()
    if not clients:
        raise setup.SetupError("NO_CLIENT: install Claude or Codex first")
    identity = setup.verify(base, key)
    # Preflight every configuration before changing any of them.
    for client in clients:
        setup.merge(
            setup.checked_read(setup.config_path(client)), client, native_entry(client, base, key)
        )
    finished = []
    try:
        for client in clients:
            receipt = storage() / (client + "-receipt.json")
            result = _original_install(client, base, key, receipt)
            finished.append((receipt, result))
    except Exception:
        conflicts = []
        for receipt, result in reversed(finished):
            if result.get("changed"):
                try:
                    setup.rollback(receipt)
                except Exception:
                    conflicts.append(result["client"])
        safe_report(
            {
                "status": "failed",
                "reason": "INSTALL_FAILED",
                "rollback_conflicts": conflicts,
                "version": VERSION,
            }
        )
        raise setup.SetupError("INSTALL_FAILED: use the bundled diagnostics") from None
    result = {
        "status": "configured_restart_required",
        "version": VERSION,
        "clients": clients,
        "identity": setup.safe_identity(identity),
        "client_loaded": False,
    }
    safe_report(result)
    return result


def doctor(repair=False):
    """Reads credentials internally, emits only allowlisted statuses to the agent."""
    clients = detect()
    results = []
    for client in clients:
        item = {"client": client}
        try:
            config = setup.parse(setup.checked_read(setup.config_path(client)), client)
            group = "mcp_servers" if client == "codex" else "mcpServers"
            entry = config.get(group, {}).get(setup.NAME)
            if not entry:
                item["status"] = "NOT_CONFIGURED"
            else:
                # Prefer new stdio entries; accept old entries only to migrate them
                # after verifying the stored Key against the pinned HTTPS server.
                auth = entry.get("env", {}).get("EP_AUTHORIZATION")
                if auth is None:
                    auth = entry.get("http_headers" if client == "codex" else "headers", {}).get("Authorization")
                if not isinstance(auth, str) or not auth.startswith("Bearer ") or not setup.valid_key(auth[7:]):
                    item["status"] = "KEY_INPUT_REQUIRED"
                elif repair:
                    _original_install(
                        client, BASE, auth[7:], storage() / (client + "-receipt.json")
                    )
                    item["status"] = "REPAIRED_RESTART_REQUIRED"
                else:
                    setup.verify(BASE, auth[7:])
                    item["status"] = "SERVER_VERIFIED_RESTART_IF_NEEDED"
        except setup.SetupError as exc:
            item["status"] = str(exc).split(":", 1)[0]
        except Exception:
            item["status"] = "LOCAL_CHECK_FAILED"
        results.append(item)
    result = {
        "version": VERSION,
        "platform": sys.platform,
        "clients": results,
        "status": "diagnosed" if clients else "NO_CLIENT",
    }
    safe_report(result)
    return result


def bridge():
    # Node and mcp-remote are bundled; never install packages on the student's PC.
    vendor = assets() / "vendor"
    arch = "arm64" if platform.machine().lower() in ("arm64", "aarch64") else "x64"
    name = "node-win-x64.exe" if sys.platform == "win32" else "node-darwin-" + arch
    node = vendor / name
    script = vendor / "node_modules/mcp-remote/dist/proxy.js"
    if not node.is_file() or not script.is_file():
        return 1
    argv = [
        str(node),
        str(script),
        BASE + "/mcp/",
        "--silent",
        "--header",
        "Authorization:${EP_AUTHORIZATION}",
    ]
    configure_tls()
    env = os.environ.copy()
    for name in ("NODE_OPTIONS", "SSL_CERT_FILE", "SSL_CERT_DIR", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        env.pop(name, None)
    env["NODE_EXTRA_CA_CERTS"] = str(setup.TLS_CA_FILE)
    env["NODE_TLS_REJECT_UNAUTHORIZED"] = "1"
    # Replace the mac process to retain stdio pipes even from the app bundle.
    if sys.platform == "win32":
        return subprocess.call(argv, env=env)
    os.execve(node, argv, env)


def show_error(message):
    # Use a short local HTML page, never a traceback containing settings/credentials.
    import html
    import webbrowser

    file = storage() / "notice.html"
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(
        '<!doctype html><meta charset="utf-8"><title>EP</title><style>'
        + setup.WEB_STYLE
        + "</style><main><h1>EP</h1><p>"
        + html.escape(message)
        + "</p></main>",
        encoding="utf-8",
    )
    webbrowser.open(file.as_uri())


def main():
    setup.entry = native_entry
    if "--bridge" in sys.argv:
        return bridge()
    if "--self-check" in sys.argv:
        # Packaged runtime smoke, no client settings or credentials touched.
        result = {
            "version": VERSION,
            "platform": sys.platform,
            "python": platform.python_version(),
            "vendor_present": (assets() / "vendor/node_modules/mcp-remote/dist/proxy.js").exists(),
        }
        print(json.dumps(result))
        return 0 if result["vendor_present"] else 1
    try:
        configure_tls()
        if "--diagnose" in sys.argv or "--repair" in sys.argv:
            print(json.dumps(doctor("--repair" in sys.argv), ensure_ascii=False))
            return 0
        if not detect():
            show_error("請先安裝並開啟 Claude 或 Codex，再開啟 EP 安裝助手。")
            return 1
        setup.install = install_all
        setup.install_web("automatic", BASE, storage() / "receipt.json")
        return 0
    except Exception:
        safe_report({"status": "failed", "reason": "SETUP_FAILED", "version": VERSION})
        show_error("設定未完成，請讓你的 agent 執行安裝助手的診斷。")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
