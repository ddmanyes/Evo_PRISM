import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
spec = importlib.util.spec_from_file_location("ep_assistant", ROOT / "installer/assistant.py")
a = importlib.util.module_from_spec(spec)
spec.loader.exec_module(a)


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(a.setup.Path, "home", lambda: tmp_path)
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.setattr(a, "storage", lambda: tmp_path / "ep")
    monkeypatch.setattr(a, "ensure_runtime", lambda: ["/synthetic/helper", "--bridge"])
    monkeypatch.setattr(a, "detect", lambda: ["claude-code", "codex"])
    monkeypatch.setattr(
        a.setup, "verify", lambda *args: {"user_id": "student", "role": "analyst", "tool_count": 77}
    )
    monkeypatch.setattr(a.setup, "entry", a.native_entry)
    return tmp_path


def test_one_key_configures_both(isolated):
    key = "epk_synthetic-only"
    result = a.install_all("automatic", a.BASE, key, isolated / "unused")
    assert result["clients"] == ["claude-code", "codex"]
    assert a.setup.config_path("claude-code").exists()
    assert a.setup.config_path("codex").exists()
    assert key not in (a.storage() / "diagnostics.json").read_text()


def test_second_failure_rolls_back_first(isolated, monkeypatch):
    path = a.setup.config_path("claude-code")
    path.write_text('{"keep":true}')
    old = a._original_install

    def fail(client, *args):
        if client == "codex":
            raise OSError("synthetic")
        return old(client, *args)

    monkeypatch.setattr(a, "_original_install", fail)
    with pytest.raises(a.setup.SetupError, match="INSTALL_FAILED"):
        a.install_all("automatic", a.BASE, "epk_synthetic-only", isolated / "unused")
    assert path.read_text() == '{"keep":true}'


def test_invalid_second_config_does_not_touch_first(isolated):
    first = a.setup.config_path("claude-code")
    first.write_text('{"keep":true}')
    second = a.setup.config_path("codex")
    second.parent.mkdir()
    second.write_text("invalid{")
    with pytest.raises(a.setup.SetupError):
        a.install_all("automatic", a.BASE, "epk_synthetic-only", isolated / "unused")
    assert first.read_text() == '{"keep":true}'


def test_diagnose_and_repair_do_not_emit_key(isolated):
    key = "epk_synthetic-only"
    a.install_all("automatic", a.BASE, key, isolated / "unused")
    for repair in (False, True):
        result = a.doctor(repair)
        assert key not in json.dumps(result)
        assert len(result["clients"]) == 2
    assert all(x["status"] == "REPAIRED_RESTART_REQUIRED" for x in result["clients"])


def test_desktop_uses_bundled_bridge(isolated, monkeypatch):
    monkeypatch.setattr(a, "ensure_runtime", lambda: ["/private/helper", "--bridge"])
    result = a.native_entry("claude-desktop", a.BASE, "epk_synthetic-only")
    assert result["command"] == "/private/helper"
    assert result["args"] == ["--bridge"]
    assert "epk_" not in str(result["args"])
    assert result["env"]["EP_AUTHORIZATION"] == "Bearer epk_synthetic-only"


def test_all_clients_use_tls_bridge(isolated):
    for client in a.SUPPORTED:
        result = a.native_entry(client, a.BASE, "epk_synthetic-only")
        assert "url" not in result
        assert result["command"] == "/synthetic/helper"
        assert result["env"]["EP_AUTHORIZATION"] == "Bearer epk_synthetic-only"


def test_diagnostic_drops_reflected_identity(isolated):
    a.safe_report({"status": "configured_restart_required", "identity": {"user_id": "epk_synthetic-only"}})
    assert "epk_synthetic-only" not in (a.storage() / "diagnostics.json").read_text()


def test_runtime_rejects_external_symlink(tmp_path):
    root = tmp_path / "runtime"
    root.mkdir()
    external = tmp_path / "outside"
    external.mkdir()
    (root / "app").symlink_to(external, target_is_directory=True)
    with pytest.raises(a.setup.SetupError, match="SYMLINK_RUNTIME_REFUSED"):
        a.validate_runtime_tree(root)


def test_runtime_accepts_internal_bundle_symlink(tmp_path):
    (tmp_path / "Resources").mkdir()
    (tmp_path / "Resources/data").write_text("synthetic")
    (tmp_path / "data").symlink_to("Resources/data")
    a.validate_runtime_tree(tmp_path)


def test_lcdda_key_installs_and_repairs(isolated):
    key = 'lcd_synthetic_student_only'
    a.install_all('automatic', a.BASE, key, isolated / 'unused')
    result = a.doctor(True)
    assert all(x['status'] == 'REPAIRED_RESTART_REQUIRED' for x in result['clients'])
    assert key not in json.dumps(result)
