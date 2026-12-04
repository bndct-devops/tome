"""SSO as the only sign-in and the automatic redirect (issue #357).

``TOME_OIDC_ONLY`` refuses the account password everywhere it used to open
something: the web sign-in, the first-run setup and OPDS. ``TOME_OIDC_AUTO_CONNECT``
is a flag for the sign-in page only. Both count only while SSO itself is fully
configured, so a broken SSO configuration never leaves a server without a way in.
"""
import bcrypt
import pytest

from backend.core.config import settings
from backend.core.security import hash_password
from backend.models.audit_log import AuditLog
from backend.models.opds_pin import OpdsPin
from backend.models.user import User, UserPermission
from backend.services.oidc import NotAllowed, resolve_user_from_claims

ISSUER = "https://idp.example.test"


@pytest.fixture()
def oidc_cfg(monkeypatch):
    monkeypatch.setattr(settings, "oidc_enabled", True)
    monkeypatch.setattr(settings, "oidc_issuer", ISSUER)
    monkeypatch.setattr(settings, "oidc_client_id", "tome")
    monkeypatch.setattr(settings, "oidc_client_secret", "secret")
    monkeypatch.setattr(settings, "oidc_auto_create", True)
    monkeypatch.setattr(settings, "oidc_role_sync", "login")
    monkeypatch.setattr(settings, "oidc_groups_claim", "groups")
    monkeypatch.setattr(settings, "oidc_admin_group", "tome-admins")
    monkeypatch.setattr(settings, "oidc_member_group", "tome-members")
    monkeypatch.setattr(settings, "oidc_guest_group", None)
    monkeypatch.setattr(settings, "oidc_default_role", "guest")
    monkeypatch.setattr(settings, "oidc_allowed_group", None)
    monkeypatch.setattr(settings, "oidc_only", False)
    monkeypatch.setattr(settings, "oidc_auto_connect", False)
    return settings


@pytest.fixture()
def sso_only(oidc_cfg, monkeypatch):
    monkeypatch.setattr(settings, "oidc_only", True)
    return settings


def _claims(sub="sub-1", email="alice@example.test", verified=True, groups=None, **extra):
    c = {"sub": sub, "iss": ISSUER, "email": email, "email_verified": verified}
    if groups is not None:
        c["groups"] = groups
    c.update(extra)
    return c


def _login(client, username="testadmin", password="adminpass123"):
    return client.post("/api/auth/login", json={"username": username, "password": password})


# ── The flags need a working SSO configuration ────────────────────────────────

def test_flags_are_off_by_default(client, oidc_cfg):
    cfg = client.get("/api/auth/oidc/config").json()
    assert cfg == {"enabled": True, "button_label": settings.oidc_button_label,
                   "only": False, "auto_connect": False}


def test_config_reports_both_flags(client, sso_only, monkeypatch):
    monkeypatch.setattr(settings, "oidc_auto_connect", True)
    cfg = client.get("/api/auth/oidc/config").json()
    assert cfg["only"] is True and cfg["auto_connect"] is True


@pytest.mark.parametrize("broken", ["oidc_enabled", "oidc_issuer", "oidc_client_id", "oidc_client_secret"])
def test_flags_are_ignored_without_working_sso(client, sso_only, monkeypatch, broken):
    """One missing SSO setting and the server behaves as if neither flag was set:
    the password still signs in."""
    monkeypatch.setattr(settings, "oidc_auto_connect", True)
    monkeypatch.setattr(settings, broken, False if broken == "oidc_enabled" else None)
    cfg = client.get("/api/auth/oidc/config").json()
    assert cfg["enabled"] is False and cfg["only"] is False and cfg["auto_connect"] is False
    assert _login(client).status_code == 200


def test_auto_connect_alone_keeps_the_password(client, oidc_cfg, monkeypatch):
    monkeypatch.setattr(settings, "oidc_auto_connect", True)
    cfg = client.get("/api/auth/oidc/config").json()
    assert cfg["auto_connect"] is True and cfg["only"] is False
    assert _login(client).status_code == 200


# ── Password sign-in ──────────────────────────────────────────────────────────

def test_password_login_works_without_the_flag(client, oidc_cfg):
    assert _login(client).status_code == 200


def test_password_login_is_refused(client, db, sso_only):
    r = _login(client)
    assert r.status_code == 403
    assert "Password sign-in is turned off" in r.json()["detail"]
    row = db.query(AuditLog).filter(AuditLog.action == "auth.login_failed").one()
    assert "SSO only" in row.details


def test_refusal_is_the_same_for_right_wrong_and_unknown(client, sso_only):
    """The answer must not tell a right password from a wrong one, or an
    account that exists from one that does not."""
    answers = {
        (r.status_code, r.json()["detail"])
        for r in (
            _login(client),
            _login(client, password="wrong"),
            _login(client, username="nobody", password="x"),
        )
    }
    assert len(answers) == 1


def test_refused_logins_never_reach_the_throttle(client, sso_only):
    """A refused attempt checks no password, so it never counts as a failed
    one: 30 of them must not turn into 429."""
    for _ in range(30):
        assert _login(client, password="wrong").status_code == 403


def test_existing_sessions_keep_working(client, sso_only):
    """Turning the flag on signs nobody out."""
    assert client.get("/api/auth/me").status_code == 200


def test_quick_connect_still_starts(client, sso_only):
    """Quick Connect involves no password: the apps sign in with it."""
    r = client.post("/api/auth/quick-connect/initiate")
    assert r.status_code == 200 and r.json()["code"]


# ── First-run setup ───────────────────────────────────────────────────────────

def test_setup_is_offered_on_an_empty_server_without_the_flag(client, db, oidc_cfg):
    db.query(UserPermission).delete()
    db.query(User).delete()
    db.flush()
    assert client.get("/api/auth/setup-needed").json() == {"setup_needed": True}


def test_no_setup_page_on_an_empty_server(client, db, sso_only):
    db.query(UserPermission).delete()
    db.query(User).delete()
    db.flush()
    assert client.get("/api/auth/setup-needed").json() == {"setup_needed": False}
    r = client.post("/api/auth/setup", json={
        "username": "first", "email": "first@example.test", "password": "longenough1"})
    assert r.status_code == 403
    assert db.query(User).count() == 0


def test_first_sso_sign_in_on_an_empty_server_is_the_admin(db, sso_only):
    """No group, default role guest: still the admin, and stored as a local
    account so role-sync cannot take the role away again."""
    u = resolve_user_from_claims(db, _claims(sub="first", groups=[]))
    assert u.role == "admin" and u.is_admin is True
    assert u.auth_source == "local" and u.oidc_sub == "first"
    assert not bcrypt.checkpw(b"", u.hashed_password.encode())

    again = resolve_user_from_claims(db, _claims(sub="first", groups=[]))
    assert again.id == u.id and again.role == "admin" and again.is_admin is True

    row = db.query(AuditLog).filter(AuditLog.action == "auth.oidc_provisioned").one()
    assert "first_admin" in row.details


def test_first_admin_is_created_even_with_auto_create_off(db, sso_only, monkeypatch):
    monkeypatch.setattr(settings, "oidc_auto_create", False)
    u = resolve_user_from_claims(db, _claims(sub="first"))
    assert u.role == "admin"


def test_first_admin_still_needs_the_allowed_group(db, sso_only, monkeypatch):
    monkeypatch.setattr(settings, "oidc_allowed_group", "tome-users")
    with pytest.raises(NotAllowed):
        resolve_user_from_claims(db, _claims(sub="outsider", groups=[]))
    assert db.query(User).count() == 0


def test_second_sso_user_gets_the_mapped_role(db, sso_only):
    resolve_user_from_claims(db, _claims(sub="first", email="a@example.test"))
    second = resolve_user_from_claims(db, _claims(sub="second", email="b@example.test", groups=[]))
    assert second.role == "guest" and second.is_admin is False and second.auth_source == "oidc"


def test_no_first_admin_rule_without_the_flag(db, oidc_cfg):
    """With the password on there is a setup page, so SSO grants nothing extra."""
    u = resolve_user_from_claims(db, _claims(sub="first", groups=[]))
    assert u.role == "guest" and u.auth_source == "oidc"


def test_no_first_admin_rule_when_accounts_exist(db, admin_user, sso_only):
    u = resolve_user_from_claims(db, _claims(sub="late", email="late@example.test", groups=[]))
    assert u.role == "guest" and u.auth_source == "oidc"


# ── A pending first password change ───────────────────────────────────────────

def _pending_user(db):
    u = User(username="made", email="made@example.test", hashed_password=hash_password("temp-pass-1"),
             is_active=True, role="member", must_change_password=True)
    db.add(u)
    db.flush()
    db.add(UserPermission(user_id=u.id))
    db.commit()
    return u


def test_sso_sign_in_settles_a_pending_password_change(db, admin_user, sso_only):
    """The account an admin made waits for a password change that can never
    happen once the password is off; SSO sign-in clears it."""
    made = _pending_user(db)
    u = resolve_user_from_claims(db, _claims(sub="made-sub", email="made@example.test"))
    assert u.id == made.id and u.must_change_password is False


def test_pending_password_change_stays_without_the_flag(db, admin_user, oidc_cfg):
    made = _pending_user(db)
    u = resolve_user_from_claims(db, _claims(sub="made-sub", email="made@example.test"))
    assert u.id == made.id and u.must_change_password is True


# ── OPDS ──────────────────────────────────────────────────────────────────────

def _add_pin(db, user, pin="1234-5678"):
    db.add(OpdsPin(user_id=user.id, label="Reader", pin_preview=pin[:3] + "...",
                   hashed_pin=bcrypt.hashpw(pin.encode(), bcrypt.gensalt()).decode()))
    db.commit()
    return pin


def _opds(client, username, password):
    # No bearer header: an OPDS app sends Basic only.
    return client.get("/opds/", auth=(username, password), headers={"Authorization": ""})


def test_opds_takes_the_account_password_without_the_flag(client, admin_user, oidc_cfg):
    assert _opds(client, "testadmin", "adminpass123").status_code == 200


def test_opds_refuses_the_account_password(client, admin_user, sso_only):
    assert _opds(client, "testadmin", "adminpass123").status_code == 401


def test_opds_pin_still_works(client, db, admin_user, sso_only):
    pin = _add_pin(db, admin_user[0])
    assert _opds(client, "testadmin", pin).status_code == 200
