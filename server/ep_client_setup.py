#!/usr/bin/env python3
"""Downloaded, standalone EP client installer. Python >=3.11, standard library only.
Never accepts credentials in arguments/environment or prints config/HTTP bodies.
"""

from __future__ import annotations

import argparse
import copy
import getpass
import hashlib
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
import warnings
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, ProxyHandler, Request, build_opener

import tomllib

VERSION = "2026.10.22.6"
TLS_CA_FILE = None
NAME = "evo-prism"
CLIENTS = ("claude-code", "claude-desktop", "codex", "antigravity")


class SetupError(Exception):
    """Only fixed, credential-free messages may be raised here."""


def origin(value):
    p = urlsplit(value)
    if (
        p.scheme not in ("http", "https")
        or not p.hostname
        or p.username
        or p.password
        or p.query
        or p.fragment
        or p.path not in ("", "/")
        or not re.fullmatch(r"[A-Za-z0-9.\-:\[\]]+", p.netloc)
    ):
        raise SetupError("INVALID_ORIGIN: use the origin from your EP installation link")
    try:
        _ = p.port
    except ValueError:
        raise SetupError("INVALID_PORT") from None
    return value.rstrip("/")


def secure_origin(value):
    value = origin(value)
    if urlsplit(value).scheme != "https":
        raise SetupError("HTTPS_REQUIRED")
    return value


def safe_identity(identity):
    # Server-controlled strings never enter reports intended for an agent.
    role = identity.get("role")
    count = identity.get("tool_count", 0)
    return {
        "role": role if role in ("viewer", "analyst", "admin") else "unknown",
        "tool_count": count if type(count) is int and 0 <= count <= 100000 else 0,
    }


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise SetupError("REDIRECT_REFUSED: ask administrator for the direct EP origin")


def request(base, path, key, payload=None, headers=None, method=None):
    base = secure_origin(base)
    context = ssl.create_default_context(cafile=str(TLS_CA_FILE) if TLS_CA_FILE else None)
    h = {"Authorization": "Bearer " + key, "Accept": "application/json, text/event-stream"}
    h.update(headers or {})
    data = None if payload is None else json.dumps(payload).encode()
    if data is not None:
        h["Content-Type"] = "application/json"
    req = Request(base + path, data=data, headers=h, method=method)
    try:
        # Never send a personal key to a configured system HTTP proxy or redirect.
        with build_opener(ProxyHandler({}), NoRedirect(), HTTPSHandler(context=context)).open(
            req, timeout=20
        ) as response:
            raw = response.read(2_000_001)
            if len(raw) > 2_000_000:
                raise SetupError("RESPONSE_TOO_LARGE")
            if not raw:
                return {}, dict(response.headers)
            text = raw.decode("utf-8")
            if "text/event-stream" in response.headers.get("Content-Type", ""):
                for block in text.replace("\r\n", "\n").split("\n\n"):
                    parts = [
                        line[5:].lstrip() for line in block.splitlines() if line.startswith("data:")
                    ]
                    if parts:
                        item = json.loads("\n".join(parts))
                        if item.get("id") == (payload or {}).get("id"):
                            return item, dict(response.headers)
                raise SetupError("MCP_RESPONSE_MISSING")
            return json.loads(text), dict(response.headers)
    except HTTPError as e:
        raise SetupError(f"HTTP_{e.code}: check network, Key validity and permissions") from None
    except (URLError, TimeoutError, OSError):
        raise SetupError("NETWORK_FAILED: connect to lab Wi-Fi and open /join") from None
    except (ValueError, UnicodeError):
        raise SetupError("INVALID_SERVER_RESPONSE") from None


def verify(base, key):
    identity, _ = request(base, "/api/whoami", key)
    if (
        not isinstance(identity.get("user_id"), str)
        or not identity["user_id"]
        or identity.get("role") not in ("viewer", "analyst", "admin")
    ):
        raise SetupError("INVALID_IDENTITY")

    def rpc(method, ident=None, params=None):
        item = {"jsonrpc": "2.0", "method": method}
        if ident is not None:
            item["id"] = ident
        if params is not None:
            item["params"] = params
        return item

    initialized, response_headers = request(
        base,
        "/mcp/",
        key,
        rpc(
            "initialize",
            1,
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "ep-client-setup", "version": VERSION},
            },
        ),
    )
    protocol = initialized.get("result", {}).get("protocolVersion")
    if not protocol:
        raise SetupError("MCP_INITIALIZE_FAILED")
    headers = {"MCP-Protocol-Version": protocol}
    session = next((v for k, v in response_headers.items() if k.lower() == "mcp-session-id"), None)
    if session:
        headers["Mcp-Session-Id"] = session
    try:
        request(base, "/mcp/", key, rpc("notifications/initialized"), headers)
        names = set()
        cursor = None
        for _ in range(20):
            listed, _ = request(
                base,
                "/mcp/",
                key,
                rpc("tools/list", 2, {"cursor": cursor} if cursor else {}),
                headers,
            )
            result = listed.get("result", {})
            names.update(t.get("name") for t in result.get("tools", []) if isinstance(t, dict))
            cursor = result.get("nextCursor")
            if not cursor:
                break
        if "bio_sample_list" not in names:
            raise SetupError("MCP_TOOLS_FAILED: bio_sample_list unavailable")
    finally:
        if session:
            try:
                request(base, "/mcp/", key, headers=headers, method="DELETE")
            except SetupError:
                pass
    # Allowlisted metadata only; never copy arbitrary server response fields.
    return safe_identity({"role": identity["role"], "tool_count": len(names)})


def config_path(client):
    home = Path.home()
    if client == "claude-code":
        return Path(os.environ.get("CLAUDE_CONFIG_DIR", str(home))) / ".claude.json"
    if client == "codex":
        return Path(os.environ.get("CODEX_HOME", str(home / ".codex"))) / "config.toml"
    if client == "antigravity":
        return home / ".gemini/antigravity/mcp_config.json"
    if sys.platform == "darwin":
        return home / "Library/Application Support/Claude/claude_desktop_config.json"
    if sys.platform == "win32":
        if not os.environ.get("APPDATA"):
            raise SetupError("APPDATA_MISSING")
        return Path(os.environ["APPDATA"]) / "Claude/claude_desktop_config.json"
    raise SetupError("DESKTOP_PLATFORM_UNSUPPORTED: use Claude Code, Codex or Antigravity")


def discover():
    found = []
    for client in CLIENTS:
        try:
            path = config_path(client)
        except SetupError:
            continue
        executable = {"claude-code": "claude", "codex": "codex", "antigravity": "antigravity"}.get(
            client
        )
        if (
            path.exists()
            or (executable and shutil.which(executable))
            or (client == "claude-desktop" and path.parent.exists())
        ):
            found.append(client)
    return {
        "version": VERSION,
        "platform": sys.platform,
        "clients": found,
        "python": ".".join(map(str, sys.version_info[:3])),
    }


def valid_key(key):
    # lcdda-issued lcd_ and EP-issued epk_ credentials use the same Bearer path.
    # Format validation is not authentication; the EP registry remains authoritative.
    return isinstance(key, str) and re.fullmatch(r"[A-Za-z0-9._~+/=-]{8,512}", key) is not None


def prompt_key(gui=False):
    if gui and sys.platform == "darwin":
        script = (
            'text returned of (display dialog "請輸入你的 EP 個人 Key（不會顯示或傳給 agent）" '
            'default answer "" with hidden answer buttons {"取消", "繼續"} '
            'default button "繼續" cancel button "取消" with title "EP 安裝設定")'
        )
        p = subprocess.run(
            ["/usr/bin/osascript", "-e", script], capture_output=True, text=True, check=False
        )
        if p.returncode:
            raise SetupError("KEY_INPUT_CANCELLED")
        key = p.stdout.strip()
    elif gui:
        try:
            import tkinter as tk
            from tkinter.simpledialog import askstring

            root = tk.Tk()
            root.withdraw()
            try:
                key = askstring(
                    "EP 安裝設定", "輸入個人 Key（不會傳給 agent）", show="*", parent=root
                )
            finally:
                root.destroy()
        except Exception:  # noqa: BLE001 - GUI errors may contain sensitive input
            raise SetupError(
                "GUI_UNAVAILABLE: student must run this command in their own terminal"
            ) from None
        if key is None:
            raise SetupError("KEY_INPUT_CANCELLED")
    else:
        # getpass must not fall back to echoed stdin, including agent-controlled pipes.
        if not sys.stdin.isatty():
            raise SetupError("PRIVATE_INPUT_REQUIRED: use --gui or a student-owned terminal")
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            try:
                key = getpass.getpass("EP 個人 Key（隱藏輸入）: ")
            except (getpass.GetPassWarning, EOFError):
                raise SetupError("PRIVATE_INPUT_UNAVAILABLE") from None
    if not valid_key(key):
        raise SetupError("INVALID_KEY_FORMAT")
    return key


def entry(client, base, key):
    base = secure_origin(base)
    headers = {"Authorization": "Bearer " + key}
    if client == "claude-code":
        return {"type": "http", "url": base + "/mcp/", "headers": headers}
    if client == "antigravity":
        return {"serverUrl": base + "/mcp/", "headers": headers}
    if client == "codex":
        return {"url": base + "/mcp/", "http_headers": headers}
    npx, node = shutil.which("npx"), shutil.which("node")
    if not npx or not node:
        raise SetupError("NODE_REQUIRED: install Node.js LTS, then retry")
    # mcp-remote receives the secret by environment, never as a process argument.
    return {
        "command": npx,
        "args": [
            "-y",
            "mcp-remote@0.1.37",
            base + "/mcp/",
            "--header",
            "Authorization:${EP_AUTHORIZATION}",
        ],
        "env": {
            "EP_AUTHORIZATION": "Bearer " + key,
            "PATH": str(Path(node).parent) + os.pathsep + os.environ.get("PATH", os.defpath),
        },
    }


def parse(raw, client):
    try:
        value = tomllib.loads(raw.decode()) if client == "codex" else json.loads(raw or b"{}")
        if not isinstance(value, dict):
            raise TypeError()
        group = "mcp_servers" if client == "codex" else "mcpServers"
        if not isinstance(value.get(group, {}), dict):
            raise TypeError()
        return value
    except (TypeError, ValueError, UnicodeError):
        raise SetupError("CONFIG_INVALID: existing configuration was not changed") from None


def merge(raw, client, desired):
    before = parse(raw, client)
    group = "mcp_servers" if client == "codex" else "mcpServers"
    expected = copy.deepcopy(before)
    expected.setdefault(group, {})[NAME] = desired
    if before == expected:
        return raw
    if client != "codex":
        return (json.dumps(expected, ensure_ascii=False, indent=2) + "\n").encode()
    # Only edit ordinary explicit EP tables. Verify whole-document semantic equality
    # before writing; complex/inline/multiline TOML fails closed rather than losing data.
    kept = []
    skipping = False
    for line in raw.decode().splitlines(keepends=True):
        if re.match(r"^\s*\[", line):
            skipping = bool(
                re.match(
                    r'^\s*\[mcp_servers\.(?:evo-prism|"evo-prism"|\'evo-prism\')(?:\.|\])', line
                )
            )
        if not skipping:
            kept.append(line)
    rendered = "".join(kept).rstrip() + '\n\n[mcp_servers."evo-prism"]\n'
    if "command" in desired:
        rendered += "command = " + json.dumps(desired["command"]) + "\n"
        rendered += "args = " + json.dumps(desired["args"]) + "\n"
        rendered += (
            "env = { "
            + ", ".join(json.dumps(k) + " = " + json.dumps(v) for k, v in desired["env"].items())
            + " }\n"
        )
    else:
        rendered += "url = " + json.dumps(desired["url"]) + "\n"
        rendered += (
            "http_headers = { Authorization = "
            + json.dumps(desired["http_headers"]["Authorization"])
            + " }\n"
        )
    encoded = rendered.encode()
    if parse(encoded, client) != expected:
        raise SetupError("COMPLEX_TOML: cannot safely merge; existing file unchanged")
    return encoded


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def checked_read(path):
    if path.is_symlink() or any(p.is_symlink() for p in path.parents):
        raise SetupError("SYMLINK_CONFIG_REFUSED")
    return path.read_bytes() if path.exists() else b""


def restrict(path):
    if sys.platform == "win32":
        who = subprocess.run(
            ["whoami", "/user", "/fo", "csv", "/nh"], capture_output=True, text=True, check=True
        )
        sid = re.search(r"S-1-\d+(?:-\d+)+", who.stdout)
        if not sid:
            raise SetupError("WINDOWS_ACL_FAILED")
        result = subprocess.run(
            ["icacls", str(path), "/inheritance:r", "/grant:r", "*" + sid[0] + ":F"],
            capture_output=True,
            check=False,
        )
        if result.returncode:
            raise SetupError("WINDOWS_ACL_FAILED")
    else:
        path.chmod(0o600)


def atomic(path, raw):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".ep-", dir=path.parent)
    temp = Path(name)
    try:
        # Apply private permissions before writing any secret bytes.
        restrict(temp)
        with os.fdopen(fd, "wb") as stream:
            fd = -1
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        if fd != -1:
            os.close(fd)
        temp.unlink(missing_ok=True)


def install(client, base, key, report):
    base = secure_origin(base)
    path = config_path(client)
    if report.absolute() == path.absolute() or report.name.startswith(path.name + ".ep-backup-"):
        raise SetupError("INVALID_REPORT_PATH")
    checked_read(report)
    raw = checked_read(path)
    existed = path.exists()
    new = merge(raw, client, entry(client, base, key))
    identity = verify(base, key)  # Authentication and tools discovery before any config mutation.
    result = {
        "status": "configured_restart_required",
        "client": client,
        "origin": base,
        "identity": safe_identity(identity),
        "config": str(path),
        "client_loaded": False,
        "version": VERSION,
        "changed": new != raw,
    }
    if new == raw:
        # Keep the previous transaction's rollback receipt across an idempotent rerun.
        if report.exists():
            previous = json.loads(checked_read(report))
            if (
                previous.get("installed_sha256") == digest(raw)
                and previous.get("config") == str(path)
                and previous.get("status") == "configured_restart_required"
            ):
                return result
        atomic(report, json.dumps(result, ensure_ascii=False).encode())
        return result
    if checked_read(path) != raw or path.exists() != existed:
        raise SetupError("CONFIG_CHANGED: close competing settings writers and retry")
    backup = path.with_name(
        path.name + ".ep-backup-" + time.strftime("%Y%m%dT%H%M%S") + "-" + os.urandom(4).hex()
    )
    if existed:
        atomic(backup, raw)
    if checked_read(path) != raw or path.exists() != existed:
        raise SetupError("CONFIG_CHANGED: no settings overwritten")
    try:
        atomic(path, new)
        if checked_read(path) != new:
            raise SetupError("WRITE_VERIFY_FAILED")
        result.update(
            {
                "backup": str(backup) if existed else None,
                "installed_sha256": digest(new),
                "original_sha256": digest(raw),
                "original_existed": existed,
            }
        )
        atomic(report, json.dumps(result, ensure_ascii=False).encode())
    except Exception:
        # Never clobber a concurrent client edit during automatic rollback.
        if checked_read(path) == new:
            if existed:
                atomic(path, raw)
            else:
                path.unlink()
        raise
    return result


def rollback(report):
    result = json.loads(checked_read(report))
    if not result.get("changed") or not result.get("installed_sha256"):
        raise SetupError("NO_CHANGE_TO_ROLL_BACK")
    path = config_path(result["client"])
    if str(path) != result["config"] or digest(checked_read(path)) != result["installed_sha256"]:
        raise SetupError("ROLLBACK_CONFLICT: settings changed since install; left untouched")
    if result["original_existed"]:
        backup = Path(result["backup"])
        if backup.parent != path.parent or not backup.name.startswith(path.name + ".ep-backup-"):
            raise SetupError("INVALID_BACKUP")
        raw = checked_read(backup)
        if digest(raw) != result["original_sha256"]:
            raise SetupError("BACKUP_CHANGED")
        atomic(path, raw)
    else:
        path.unlink()
    result["status"] = "rolled_back"
    atomic(report, json.dumps(result).encode())
    return {"status": "rolled_back", "client": result["client"]}


# Private local web form. The LAN server never receives a browser-submitted Key.
WEB_STYLE = """
*{box-sizing:border-box}body{margin:0;min-height:100vh;display:grid;place-items:center;
background:#f7f8fa;color:#18212d;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif}
main{width:min(380px,calc(100vw - 40px));padding:36px;background:white;border:1px solid #e8ebef;
border-radius:20px;box-shadow:0 12px 40px #18212d08}h1{font-size:24px;letter-spacing:-.6px;margin:0 0 28px}
input,button{width:100%;font:inherit;border-radius:10px;padding:14px 16px}
input{border:1px solid #ccd3dc;outline:none}input:focus{border-color:#3165dc;box-shadow:0 0 0 3px #3165dc18}
button{border:0;background:#2459d2;color:white;margin-top:14px;cursor:pointer;font-weight:600}
button:hover{background:#1c49b0}p{font-size:14px;line-height:1.6;color:#606c7b;margin:16px 0 0}
.error{color:#b42318;margin:0 0 16px}.done{font-size:21px;margin-bottom:0}
"""


WEB_CLOSE_GRACE = 3
WEB_LEASE_SECONDS = 90


def web_page(token, message="", done=False):
    import html

    body = (
        '<h1 class="done">設定完成</h1><p>請重新開啟 agent。</p>'
        if done
        else "<h1>EP</h1>"
        + ('<p class="error" role="alert">' + html.escape(message) + "</p>" if message else "")
        + '<form method="post" action="/'
        + token
        + '/install" autocomplete="off">'
        '<input type="hidden" name="csrf" value="' + token + '">'
        '<input type="password" name="key" aria-label="個人 Key" placeholder="輸入個人 Key" '
        'autocomplete="off" spellcheck="false" required autofocus maxlength="512">'
        '<button type="submit">安裝</button></form>'
    )
    lifecycle = (
        ""
        if done
        else (
            '<script nonce="' + token + '">'
            "const endpoint=" + json.dumps("/" + token) + ";"
            'const alive=()=>fetch(endpoint+"/alive",{method:"POST",credentials:"omit"}).catch(()=>{});'
            "alive();setInterval(alive,15000);"
            'addEventListener("pageshow",alive);'
            'addEventListener("pagehide",()=>navigator.sendBeacon(endpoint+"/close",""));'
            "</script>"
        )
    )
    return (
        '<!doctype html><html lang="zh-Hant"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        "<title>EP 安裝</title><style>"
        + WEB_STYLE
        + "</style><main>"
        + body
        + "</main>"
        + lifecycle
        + "</html>"
    ).encode()


def local_web_server(client, base, report):
    """Bind only IPv4 loopback; exact Host/Origin plus a per-launch CSRF capability."""
    import secrets
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from urllib.parse import parse_qs

    token = secrets.token_urlsafe(32)
    state = {"result": None, "last_seen": time.monotonic(), "closed_at": None}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass  # Never log a submitted Key, request path, or request body.

        def setup(self):
            super().setup()
            self.connection.settimeout(5)

        def respond(self, code, data=b""):
            self.send_response(code)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header(
                "Content-Security-Policy",
                f"default-src 'none'; script-src 'nonce-{token}'; connect-src 'self'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
            )
            self.end_headers()
            self.wfile.write(data)

        def trusted(self):
            return self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"

        def do_GET(self):
            if not self.trusted() or self.path != "/" + token:
                return self.respond(404)
            state.update(last_seen=time.monotonic(), closed_at=None)
            self.respond(200, web_page(token, done=state["result"] is not None))

        def do_POST(self):
            expected = f"http://127.0.0.1:{self.server.server_port}"
            if (
                not self.trusted()
                or self.path
                not in {"/" + token + suffix for suffix in ("/install", "/alive", "/close")}
                or self.headers.get("Origin") != expected
                or self.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin"
            ):
                return self.respond(403)
            if self.path.endswith(("/alive", "/close")):
                # These requests carry no Key. Require the same origin and capability.
                if (
                    self.headers.get("Transfer-Encoding")
                    or self.headers.get("Content-Length", "0") != "0"
                ):
                    return self.respond(400)
                if self.path.endswith("/close"):
                    state["closed_at"] = time.monotonic()
                else:
                    state.update(last_seen=time.monotonic(), closed_at=None)
                return self.respond(204)
            state.update(last_seen=time.monotonic(), closed_at=None)
            if state["result"] is not None:
                return self.respond(200, web_page(token, done=True))
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if (
                    not 0 < length <= 4096
                    or self.headers.get_content_type() != "application/x-www-form-urlencoded"
                ):
                    return self.respond(400)
                fields = parse_qs(
                    self.rfile.read(length).decode("utf-8"), strict_parsing=True, max_num_fields=2
                )
                if set(fields) != {"csrf", "key"} or any(len(v) != 1 for v in fields.values()):
                    return self.respond(400)
                if not secrets.compare_digest(fields["csrf"][0], token):
                    return self.respond(403)
                key = fields["key"][0].strip()
                if not valid_key(key):
                    return self.respond(200, web_page(token, "請確認 Key 是否完整。"))
                state["result"] = install(client, base, key, report)
            except SetupError as exc:
                reason = str(exc)
                message = (
                    "Key 無效，請確認後再試一次。"
                    if reason.startswith("HTTP_401")
                    else "連線失敗，請確認 Tailscale 已連線。"
                    if reason.startswith("NETWORK_FAILED")
                    else "設定未完成，請 agent 協助檢查。"
                )
                return self.respond(200, web_page(token, message))
            except Exception:  # noqa: BLE001 - never echo submitted credentials or config errors
                return self.respond(200, web_page(token, "設定未完成，請 agent 協助檢查。"))
            self.respond(200, web_page(token, done=True))

    server = HTTPServer(("127.0.0.1", 0), Handler)
    server.timeout = 1
    return server, f"http://127.0.0.1:{server.server_port}/{token}", state


def install_web(client, base, report):
    import webbrowser

    server, url, state = local_web_server(client, base, report)
    try:
        print(json.dumps({"status": "waiting_for_key", "local_url": url}), flush=True)
        if not webbrowser.open(url, new=1):
            raise SetupError("BROWSER_OPEN_FAILED")
        deadline = time.monotonic() + 600
        while state["result"] is None and time.monotonic() < deadline:
            server.handle_request()
            now = time.monotonic()
            if state["result"] is None and (
                (state["closed_at"] is not None and now - state["closed_at"] >= WEB_CLOSE_GRACE)
                or now - state["last_seen"] >= WEB_LEASE_SECONDS
            ):
                return {"status": "cancelled"}
        if state["result"] is None:
            return {"status": "cancelled"}
        return state["result"]
    finally:
        server.server_close()


class SafeParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "Invalid options. Use --help. Never pass a Key as an argument.\n")


def main():
    parser = SafeParser(description=__doc__)
    parser.add_argument("--discover", action="store_true")
    parser.add_argument("--client", choices=CLIENTS)
    parser.add_argument("--origin")
    parser.add_argument("--gui", action="store_true")
    parser.add_argument("--web", action="store_true")
    parser.add_argument("--rollback", type=Path, metavar="RECEIPT")
    parser.add_argument("--report", type=Path, default=Path.home() / ".ep-setup/receipt.json")
    args = parser.parse_args()
    try:
        if args.discover:
            result = discover()
        elif args.rollback:
            result = rollback(args.rollback)
        else:
            if not args.client or not args.origin:
                raise SetupError("CLIENT_AND_ORIGIN_REQUIRED: run --discover first")
            base = secure_origin(args.origin)
            # Validate config and dependencies with a non-secret placeholder first.
            merge(
                checked_read(config_path(args.client)),
                args.client,
                entry(args.client, base, "epk_placeholder"),
            )
            result = (
                install_web(args.client, base, args.report)
                if args.web
                else install(args.client, base, prompt_key(args.gui), args.report)
            )
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except SetupError as e:
        print(json.dumps({"status": "failed", "reason": str(e)}))
        return 1
    except (Exception, KeyboardInterrupt):  # noqa: BLE001 - redact arbitrary secret-bearing errors
        # Exceptions may contain server bodies or parsed secret config: never emit them.
        print(json.dumps({"status": "failed", "reason": "LOCAL_OPERATION_FAILED_OR_CANCELLED"}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
