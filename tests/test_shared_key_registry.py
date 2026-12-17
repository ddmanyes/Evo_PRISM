import hashlib
import json
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from server.auth import authenticate_token
from server.identity import Identity, KeyState, Role
from scripts.sync_lcdda_ep_registry import snapshot

KEY = "lcd_synthetic_student_only"
DIGEST = hashlib.sha256(KEY.encode()).hexdigest()
UID = "b0000000-0000-4000-8000-000000000001"


@pytest.fixture
def registry(tmp_path, monkeypatch):
    path = tmp_path / "registry.json"
    monkeypatch.setenv("EP_LCDDA_REGISTRY", str(path))

    def write(role="member", revoked=False, expiry=None, age=0):
        payload = snapshot(
            [
                dict(
                    digest=DIGEST,
                    user_id=UID,
                    role=role,
                    revoked=revoked,
                    expires_at=expiry,
                )
            ],
            time.time() - age,
        )
        path.write_text(json.dumps(payload))

    write()
    return write


@pytest.mark.parametrize(
    "role,expected", [("member", Role.ANALYST), ("reader", Role.VIEWER)]
)
def test_same_lcdda_key_maps_uuid_and_least_privilege(registry, role, expected):
    registry(role=role)
    result = authenticate_token(KEY, lookup_fn=lambda _: None, owner_tokens=[])
    assert result.identity == Identity(UID, expected)


@pytest.mark.parametrize("revoked,expiry", [(True, None), (False, 0)])
def test_revocation_and_expiry_deny_even_owner_fallback(registry, revoked, expiry):
    registry(revoked=revoked, expiry=expiry)
    result = authenticate_token(
        KEY, lookup_fn=lambda _: Identity(UID, Role.ANALYST), owner_tokens=[KEY]
    )
    assert not result.accepted


def test_local_revocation_wins(registry):
    assert not authenticate_token(
        KEY, lookup_fn=lambda _: KeyState.REVOKED, owner_tokens=[KEY]
    ).accepted


def test_identity_conflict_rejected(registry):
    assert not authenticate_token(
        KEY, lookup_fn=lambda _: Identity("different", Role.ADMIN), owner_tokens=[]
    ).accepted


def test_unknown_never_automatically_enrolled(registry):
    assert not authenticate_token(
        "lcd_unknown_synthetic", lookup_fn=lambda _: None, owner_tokens=[]
    ).accepted


def test_stale_registry_fails_closed(registry):
    registry(age=181)
    result = authenticate_token(KEY, lookup_fn=lambda _: None, owner_tokens=[KEY])
    assert not result.accepted and result.reason == "registry_unavailable"


def test_disabled_registry_preserves_existing_auth(monkeypatch):
    monkeypatch.delenv("EP_LCDDA_REGISTRY", raising=False)
    assert authenticate_token(
        KEY, lookup_fn=lambda _: Identity(UID, Role.VIEWER), owner_tokens=[]
    ).accepted


def test_admin_not_exportable():
    with pytest.raises(ValueError):
        snapshot(
            [
                dict(
                    digest=DIGEST,
                    user_id=UID,
                    role="admin",
                    revoked=False,
                    expires_at=None,
                )
            ],
            time.time(),
        )


def test_no_raw_key_in_snapshot():
    payload = snapshot(
        [
            dict(
                digest=DIGEST,
                user_id=UID,
                role="member",
                revoked=False,
                expires_at=None,
            )
        ],
        time.time(),
    )
    assert KEY not in json.dumps(payload)


def test_corrupt_registry_fails_closed(tmp_path, monkeypatch):
    path = tmp_path / "bad.json"
    path.write_text("{broken")
    monkeypatch.setenv("EP_LCDDA_REGISTRY", str(path))
    assert not authenticate_token(
        KEY, lookup_fn=lambda _: None, owner_tokens=[KEY]
    ).accepted


def test_local_lookup_failure_never_falls_through_to_shared_or_owner(registry):
    def broken(_):
        raise OSError('synthetic sensitive error')
    result = authenticate_token(KEY, lookup_fn=broken, owner_tokens=[KEY])
    assert not result.accepted and result.reason == 'registry_unavailable'
