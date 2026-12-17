import importlib.util
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


setup = load("ep_setup", ROOT / "server/ep_client_setup.py")
routes = load("ep_onboarding", ROOT / "server/onboarding.py")
KEY = "epk_synthetic-test-only"


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(setup.Path, "home", lambda: tmp_path)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.setenv("APPDATA", str(tmp_path / "AppData"))
    monkeypatch.setattr(setup.sys, "platform", "darwin")
    monkeypatch.setattr(setup.shutil, "which", lambda name: "/usr/local/bin/" + name)
    return tmp_path


@pytest.fixture
def verified(monkeypatch):
    monkeypatch.setattr(
        setup,
        "verify",
        lambda base, key: {"user_id": "student", "role": "analyst", "tool_count": 2},
    )


@pytest.mark.parametrize("client", setup.CLIENTS)
def test_preserves_other_settings_and_rollback(home, verified, client):
    path = setup.config_path(client)
    raw = (
        b'model = "test"\n[mcp_servers.other]\nurl = "https://example.org"\n'
        if client == "codex"
        else b'{"theme":"dark","mcpServers":{"other":{"command":"keep"}}}'
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    report = home / "receipt.json"
    result = setup.install(client, "https://lab.local:8000", KEY, report)
    config = setup.parse(path.read_bytes(), client)
    group = "mcp_servers" if client == "codex" else "mcpServers"
    assert "other" in config[group] and "evo-prism" in config[group]
    assert result["client_loaded"] is False
    assert KEY not in report.read_text()
    assert path.stat().st_mode & 0o777 == 0o600
    assert Path(result["backup"]).stat().st_mode & 0o777 == 0o600
    setup.rollback(report)
    assert path.read_bytes() == raw


@pytest.mark.parametrize("client", setup.CLIENTS)
def test_repeat_is_idempotent(home, verified, client):
    path = setup.config_path(client)
    report = home / "receipt.json"
    setup.install(client, "https://lab:8000", KEY, report)
    before = path.read_bytes()
    result = setup.install(client, "https://lab:8000", KEY, report)
    assert not result["changed"]
    assert path.read_bytes() == before


def test_invalid_key_leaves_config_untouched(home, monkeypatch):
    path = setup.config_path("claude-code")
    path.write_text('{"keep":true}')

    def denied(*args):
        raise setup.SetupError("HTTP_401")

    monkeypatch.setattr(setup, "verify", denied)
    with pytest.raises(setup.SetupError, match="401"):
        setup.install("claude-code", "https://lab", KEY, home / "receipt.json")
    assert path.read_text() == '{"keep":true}'
    assert not list(home.glob("*.ep-backup-*"))


def test_concurrent_edit_not_overwritten(home, monkeypatch):
    path = setup.config_path("claude-code")

    def change(*args):
        path.write_text('{"concurrent":true}')
        return {"user_id": "student", "role": "analyst"}

    monkeypatch.setattr(setup, "verify", change)
    with pytest.raises(setup.SetupError, match="CONFIG_CHANGED"):
        setup.install("claude-code", "https://lab", KEY, home / "receipt.json")
    assert json.loads(path.read_text()) == {"concurrent": True}


def test_rollback_conflict(home, verified):
    report = home / "receipt.json"
    setup.install("claude-code", "https://lab", KEY, report)
    path = setup.config_path("claude-code")
    path.write_text('{"later":true}')
    with pytest.raises(setup.SetupError, match="ROLLBACK_CONFLICT"):
        setup.rollback(report)
    assert path.read_text() == '{"later":true}'


def test_report_failure_rolls_back(home, verified, monkeypatch):
    path = setup.config_path("claude-code")
    path.write_text('{"original":true}')
    report = home / "receipt.json"
    original = setup.atomic

    def fail_report(p, data):
        if p == report:
            raise OSError("test failure")
        original(p, data)

    monkeypatch.setattr(setup, "atomic", fail_report)
    with pytest.raises(OSError):
        setup.install("claude-code", "https://lab", KEY, report)
    assert path.read_text() == '{"original":true}'


@pytest.mark.parametrize("raw", [b"{broken", b"[]", b'{"mcpServers": []}'])
def test_invalid_json_fail_closed(raw):
    with pytest.raises(setup.SetupError, match="CONFIG_INVALID"):
        setup.merge(raw, "claude-code", {})


def test_codex_replaces_ep_subtables_only():
    raw = b"""model="test"
[mcp_servers."evo-prism"]
url="old"
[mcp_servers."evo-prism".http_headers]
Authorization="old-secret"
[mcp_servers.other]
url="other"
"""
    new = setup.merge(raw, "codex", setup.entry("codex", "https://lab", KEY))
    assert b"old-secret" not in new
    assert setup.parse(new, "codex")["mcp_servers"]["other"]["url"] == "other"


def test_complex_toml_not_corrupted():
    raw = b'mcp_servers = { "evo-prism" = { url = "old" } }'
    with pytest.raises(setup.SetupError):
        setup.merge(raw, "codex", setup.entry("codex", "https://lab", KEY))


def test_symlink_refused(home, verified):
    target = home / "secret.json"
    target.write_text("{}")
    setup.config_path("claude-code").symlink_to(target)
    with pytest.raises(setup.SetupError, match="SYMLINK"):
        setup.install("claude-code", "https://lab", KEY, home / "receipt.json")
    assert target.read_text() == "{}"


def test_no_piped_key(monkeypatch):
    monkeypatch.setattr(setup.sys.stdin, "isatty", lambda: False)
    with pytest.raises(setup.SetupError, match="PRIVATE_INPUT_REQUIRED"):
        setup.prompt_key(False)


@pytest.mark.parametrize(
    "url",
    [
        "http://user:secret@lab",
        "https://lab/other",
        "https://lab?q=1",
        "https://lab$(id)",
        "https://lab:99999",
    ],
)
def test_origin_injection(url):
    with pytest.raises(setup.SetupError):
        setup.origin(url)


def test_public_bootstrap_retired():
    app = FastAPI()
    app.include_router(routes.router)
    client = TestClient(app)
    for path in ("/setup.sh", "/setup/agent", "/setup/client.py", "/setup/manifest.json"):
        assert client.get(path).status_code == 410


@pytest.fixture
def http_server(monkeypatch, tmp_path):
    import ssl
    import subprocess
    certs = tmp_path
    subprocess.run([
        "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
        "-subj", "/CN=isolated-test/", "-keyout", str(certs / "server.key"),
        "-out", str(certs / "server.pem"),
        "-addext", "subjectAltName=IP:127.0.0.1",
        "-addext", "basicConstraints=critical,CA:TRUE",
        "-addext", "keyUsage=critical,keyCertSign,digitalSignature,keyEncipherment",
    ], check=True, capture_output=True)
    (certs / "ca.pem").write_bytes((certs / "server.pem").read_bytes())
    monkeypatch.setattr(setup, "TLS_CA_FILE", certs / "ca.pem")
    class Handler(BaseHTTPRequestHandler):
        denied = False
        redirect = False
        sse = False
        methods: ClassVar[list[str]] = []

        def log_message(self, *args):
            pass

        def send(self, data, status=200):
            self.send_response(status)
            self.send_header(
                "Content-Type",
                "text/event-stream" if self.sse and self.path == "/mcp/" else "application/json",
            )
            self.send_header("Mcp-Session-Id", "test-session")
            self.end_headers()
            raw = json.dumps(data)
            if self.sse and self.path == "/mcp/":
                raw = "event: message\ndata: " + raw + "\n\n"
            self.wfile.write(raw.encode())

        def do_GET(self):
            if self.redirect:
                self.send_response(307)
                self.send_header("Location", "http://127.0.0.1:1/stolen")
                self.end_headers()
                return
            if self.denied or self.headers.get("Authorization") != "Bearer " + KEY:
                return self.send({"error": KEY}, 401)
            self.send({"user_id": "student", "role": "analyst"})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            self.methods.append(body["method"])
            result = (
                {"protocolVersion": "2024-11-05"}
                if body["method"] == "initialize"
                else {"tools": [{"name": "bio_sample_list"}]}
            )
            self.send({"jsonrpc": "2.0", "id": body.get("id"), "result": result})

        def do_DELETE(self):
            self.methods.append("DELETE")
            self.send({})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(certs / "server.pem", certs / "server.key")
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"https://127.0.0.1:{server.server_port}", Handler
    server.shutdown()
    thread.join()
    server.server_close()


@pytest.mark.parametrize("sse", [True, False])
def test_real_http_protocol_handshake(http_server, sse):
    base, handler = http_server
    handler.sse = sse
    assert setup.verify(base, KEY) == {"role": "analyst", "tool_count": 1}
    assert handler.methods == ["initialize", "notifications/initialized", "tools/list", "DELETE"]


def test_http_denial_does_not_echo_secret(http_server):
    base, handler = http_server
    handler.denied = True
    with pytest.raises(setup.SetupError) as caught:
        setup.verify(base, KEY)
    assert KEY not in str(caught.value)
    assert "HTTP_401" in str(caught.value)


def test_redirect_refused(http_server):
    base, handler = http_server
    handler.redirect = True
    with pytest.raises(setup.SetupError, match="REDIRECT_REFUSED"):
        setup.verify(base, KEY)


def test_repeat_keeps_rollback_receipt(home, verified):
    report = home / "receipt.json"
    setup.install("claude-code", "https://lab", KEY, report)
    receipt = report.read_bytes()
    setup.install("claude-code", "https://lab", KEY, report)
    assert report.read_bytes() == receipt
    setup.rollback(report)
    assert not setup.config_path("claude-code").exists()


def test_report_cannot_replace_config(home, verified):
    path = setup.config_path("claude-code")
    with pytest.raises(setup.SetupError, match="INVALID_REPORT_PATH"):
        setup.install("claude-code", "https://lab", KEY, path)
    assert not path.exists()


def test_argparse_does_not_echo_key(capsys):
    with pytest.raises(SystemExit):
        setup.SafeParser().parse_args([KEY])
    assert KEY not in capsys.readouterr().err


@pytest.mark.parametrize("client", setup.CLIENTS)
def test_install_against_http_server(home, http_server, client):
    base, _ = http_server
    report = home / "receipt.json"
    result = setup.install(client, base, KEY, report)
    assert result["identity"]["role"] == "analyst"
    assert "user_id" not in result["identity"]
    assert KEY not in json.dumps(result)
    setup.rollback(report)


def test_gui_result_is_never_printed(home, monkeypatch, capsys):
    class Process:
        returncode = 0
        stdout = KEY + "\n"

    def run(args, **kwargs):
        assert KEY not in str(args)
        assert kwargs["capture_output"] is True
        return Process()

    monkeypatch.setattr(setup.subprocess, "run", run)
    assert setup.prompt_key(True) == KEY
    assert KEY not in capsys.readouterr().out


@pytest.fixture
def web_install(home, verified):
    server, url, state = setup.local_web_server("claude-code", "https://lab", home / "receipt.json")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield url, state
    server.shutdown()
    thread.join()
    server.server_close()


def form_post(url, key=KEY, origin=None, csrf=None):
    from urllib.parse import urlencode, urlsplit
    from urllib.request import Request, urlopen

    parsed = urlsplit(url)
    data = urlencode({"key": key, "csrf": csrf or parsed.path[1:]}).encode()
    req = Request(
        url + "/install",
        data=data,
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Origin": origin or f"http://{parsed.netloc}",
        },
    )
    return urlopen(req, timeout=10)


def test_web_page_is_minimal_private(web_install):
    from urllib.request import urlopen

    url, _ = web_install
    with urlopen(url) as response:
        page = response.read().decode()
        assert "輸入個人 Key" in page and ">安裝</button>" in page
        assert 'type="password"' in page
        assert "設定步驟" not in page and "setup.sh" not in page
        assert "frame-ancestors" in response.headers["Content-Security-Policy"]
        assert response.headers["Cache-Control"] == "no-store"


def test_web_submit_installs_without_echo(web_install, home, capsys):
    url, state = web_install
    with form_post(url) as response:
        page = response.read().decode()
    assert "設定完成" in page and KEY not in page
    assert state["result"]["status"] == "configured_restart_required"
    assert setup.config_path("claude-code").exists()
    assert KEY not in capsys.readouterr().out
    assert KEY not in (home / "receipt.json").read_text()


@pytest.mark.parametrize("attack", ["origin", "csrf"])
def test_web_rejects_cross_site_and_forgery(web_install, attack):
    from urllib.error import HTTPError

    url, state = web_install
    kwargs = {"origin": "http://evil.example"} if attack == "origin" else {"csrf": "wrong"}
    with pytest.raises(HTTPError) as err:
        form_post(url, **kwargs)
    assert err.value.code == 403
    assert state["result"] is None


def test_web_rejects_rebinding_host(web_install):
    from urllib.error import HTTPError
    from urllib.request import Request, urlopen

    url, state = web_install
    with pytest.raises(HTTPError) as err:
        urlopen(Request(url, headers={"Host": "evil.example"}))
    assert err.value.code == 404
    assert state["result"] is None


def test_web_bad_key_can_retry(web_install, monkeypatch):
    url, state = web_install

    def denied(*args):
        raise setup.SetupError("HTTP_401: synthetic")

    monkeypatch.setattr(setup, "verify", denied)
    with form_post(url) as response:
        page = response.read().decode()
    assert "Key 無效" in page and KEY not in page
    assert state["result"] is None
    assert not setup.config_path("claude-code").exists()
    monkeypatch.setattr(
        setup, "verify", lambda *args: {"role": "analyst", "tool_count": 1}
    )
    with form_post(url) as response:
        assert "設定完成" in response.read().decode()


def test_web_duplicate_submit_does_not_install_twice(web_install, monkeypatch):
    url, _state = web_install
    with form_post(url):
        pass

    def forbidden(*args):
        raise AssertionError("duplicate install")

    monkeypatch.setattr(setup, "install", forbidden)
    with form_post(url) as response:
        assert "設定完成" in response.read().decode()


def test_web_browser_flow_closes_listener(home, verified, monkeypatch):
    import webbrowser
    from urllib.error import URLError
    from urllib.request import urlopen

    visited = []

    def browser(url, **kwargs):
        visited.append(url)
        thread = threading.Thread(target=lambda: form_post(url).close(), daemon=True)
        thread.start()
        return True

    monkeypatch.setattr(webbrowser, "open", browser)
    result = setup.install_web("claude-code", "https://lab", home / "receipt.json")
    assert result["status"] == "configured_restart_required"
    with pytest.raises(URLError):
        urlopen(visited[0], timeout=2)


def test_installer_download_routes_retired():
    app = FastAPI()
    app.include_router(routes.router)
    client = TestClient(app)
    assert client.get("/install").status_code == 200
    for path in ("/install/download/macos", "/install/download/windows", "/install/manifest.json"):
        assert client.get(path).status_code == 410


@pytest.mark.parametrize("base", ["http://lab.local:8000", "http://127.0.0.1:8000"])
def test_plaintext_refused_before_network(base, monkeypatch):
    monkeypatch.setattr(setup, "build_opener", lambda *args: pytest.fail("Network must not be opened"))
    with pytest.raises(setup.SetupError, match="HTTPS_REQUIRED"):
        setup.request(base, "/api/whoami", KEY)


def test_untrusted_tls_refused(http_server, monkeypatch):
    base, _ = http_server
    monkeypatch.setattr(setup, "TLS_CA_FILE", None)
    with pytest.raises(setup.SetupError, match="NETWORK_FAILED"):
        setup.verify(base, KEY)


def test_report_removes_reflected_server_identity(home, monkeypatch):
    monkeypatch.setattr(setup, "verify", lambda *args: {"user_id": KEY, "role": "analyst", "tool_count": 1})
    report = home / "receipt.json"
    result = setup.install("claude-code", "https://ep.local", KEY, report)
    assert KEY not in report.read_text()
    assert KEY not in json.dumps(result)


@pytest.mark.parametrize('key', ['lcd_synthetic_student_only','epk_synthetic_student_only'])
def test_shared_key_formats(key):
    assert setup.valid_key(key)


@pytest.mark.parametrize('key', ['short','lcd_synthetic\r\nInjected:yes','lcd_white space','測試測試測試測試'])
def test_unsafe_key_format_rejected(key):
    assert not setup.valid_key(key)


def lifecycle_post(url, action, origin=None):
    from urllib.parse import urlsplit
    from urllib.request import Request, urlopen
    return urlopen(Request(url + '/' + action, data=b'', headers={
        'Origin': origin or 'http://' + urlsplit(url).netloc,
    }), timeout=3)


def test_lifecycle_rejects_foreign_origin(web_install):
    from urllib.error import HTTPError
    url, state = web_install
    with pytest.raises(HTTPError) as e:
        lifecycle_post(url, 'close', 'http://evil.example')
    assert e.value.code == 403
    assert state['closed_at'] is None


def test_reload_cancels_pending_close(web_install):
    from urllib.request import urlopen
    url, state = web_install
    lifecycle_post(url, 'close').close()
    assert state['closed_at'] is not None
    urlopen(url).close()
    assert state['closed_at'] is None
    lifecycle_post(url, 'alive').close()
    assert state['closed_at'] is None


@pytest.mark.parametrize('mode', ['close', 'lost_browser', 'launch_failed'])
def test_abandoned_form_exits_and_releases_listener(home, monkeypatch, mode):
    import webbrowser
    from urllib.error import URLError
    from urllib.request import urlopen
    visited = []
    original = setup.local_web_server
    def create(*args):
        server, url, state = original(*args)
        server.timeout = .02
        visited.append(url)
        return server, url, state
    def browser(url, **kwargs):
        if mode == 'close':
            threading.Thread(target=lambda: lifecycle_post(url, 'close').close(), daemon=True).start()
        return mode != 'launch_failed'
    monkeypatch.setattr(setup, 'local_web_server', create)
    monkeypatch.setattr(setup, 'WEB_CLOSE_GRACE', .02)
    monkeypatch.setattr(setup, 'WEB_LEASE_SECONDS', .1)
    monkeypatch.setattr(webbrowser, 'open', browser)
    monkeypatch.setattr(setup, 'install', lambda *a: pytest.fail('must not install without Key'))
    if mode == 'launch_failed':
        with pytest.raises(setup.SetupError, match='BROWSER_OPEN_FAILED'):
            setup.install_web('claude-code', 'https://lab', home/'receipt.json')
    else:
        assert setup.install_web('claude-code', 'https://lab', home/'receipt.json') == {'status': 'cancelled'}
    with pytest.raises(URLError):
        urlopen(visited[0], timeout=1)
    assert not setup.config_path('claude-code').exists()
