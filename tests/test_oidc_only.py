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
DEVICE = {"name": "Test phone", "platform": "ios", "app_version": "1.0"}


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


def test_refused_logins_are_throttled_like_wrong_passwords(client, db, sso_only):
    """Repeats end in 429, so they cannot fill the audit log without limit."""
    answers = [_login(client, password="wrong").status_code for _ in range(40)]
    assert answers[0] == 403 and answers[-1] == 429
    assert db.query(AuditLog).filter(AuditLog.action == "auth.login_failed").count() == answers.count(403)


def test_existing_sessions_keep_working(client, sso_only):
    """Turning the flag on signs nobody out."""
    assert client.get("/api/auth/me").status_code == 200


def test_quick_connect_still_starts(client, sso_only):
    """Quick Connect involves no password: the apps sign in with it."""
    r = client.post("/api/auth/quick-connect/initiate")
    assert r.status_code == 200 and r.json()["code"]


def test_quick_connect_pairs_an_app_end_to_end(client, sso_only):
    """What the Tome app does when it cannot use a password: ask for a code,
    somebody signed in approves it, the app's poll (it names its device)
    returns a working sign-in."""
    start = client.post("/api/auth/quick-connect/initiate").json()
    assert client.post("/api/auth/quick-connect/authorize", json={"code": start["code"]}).status_code == 200
    r = client.post(
        "/api/auth/quick-connect/poll",
        json={"code": start["code"], "poll_token": start["poll_token"], "device": DEVICE},
        headers={"Authorization": ""},
    )
    assert r.status_code == 200 and r.json()["status"] == "authorized"
    me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {r.json()['access_token']}"})
    assert me.status_code == 200 and me.json()["username"] == "testadmin"


def test_an_app_login_with_a_device_is_refused_too(client, sso_only):
    r = client.post("/api/auth/login", json={
        "username": "testadmin", "password": "adminpass123", "device": DEVICE})
    assert r.status_code == 403
    assert "Quick Connect" in r.json()["detail"]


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


@pytest.fixture()
def no_admin_group(sso_only, monkeypatch):
    monkeypatch.setattr(settings, "oidc_admin_group", None)
    return settings


def test_first_sso_sign_in_on_an_empty_server_is_the_admin(db, no_admin_group):
    """No admin group is configured, so nobody could ever be admin: the first
    person is, stored as a local account so role-sync cannot take it away."""
    u = resolve_user_from_claims(db, _claims(sub="first", groups=[]))
    assert u.role == "admin" and u.is_admin is True
    assert u.auth_source == "local" and u.oidc_sub == "first"
    assert not bcrypt.checkpw(b"", u.hashed_password.encode())

    again = resolve_user_from_claims(db, _claims(sub="first", groups=[]))
    assert again.id == u.id and again.role == "admin" and again.is_admin is True

    row = db.query(AuditLog).filter(AuditLog.action == "auth.oidc_provisioned").one()
    assert "first_admin" in row.details


def test_first_admin_is_created_even_with_auto_create_off(db, no_admin_group, monkeypatch):
    monkeypatch.setattr(settings, "oidc_auto_create", False)
    u = resolve_user_from_claims(db, _claims(sub="first"))
    assert u.role == "admin"


def test_first_admin_still_needs_the_allowed_group(db, no_admin_group, monkeypatch):
    monkeypatch.setattr(settings, "oidc_allowed_group", "tome-users")
    with pytest.raises(NotAllowed):
        resolve_user_from_claims(db, _claims(sub="outsider", groups=[]))
    assert db.query(User).count() == 0


def test_second_sso_user_gets_the_mapped_role(db, no_admin_group):
    resolve_user_from_claims(db, _claims(sub="first", email="a@example.test"))
    second = resolve_user_from_claims(db, _claims(sub="second", email="b@example.test", groups=[]))
    assert second.role == "guest" and second.is_admin is False and second.auth_source == "oidc"


# With an admin group the IdP decides, also on an empty server.

def test_with_an_admin_group_an_outsider_cannot_take_an_empty_server(db, sso_only):
    """A shared IdP: an ordinary person opens the new server before the
    operator does. They must not become admin, nor get any account."""
    with pytest.raises(NotAllowed):
        resolve_user_from_claims(db, _claims(sub="early-bird", groups=["tome-members"]))
    assert db.query(User).count() == 0
    assert db.query(AuditLog).filter(AuditLog.action == "auth.oidc_denied").count() == 1


def test_with_an_admin_group_its_member_is_the_first_admin(db, sso_only, monkeypatch):
    """Created even with auto-create off, and as an ordinary oidc account: the
    IdP stays in charge, so leaving the group takes the role away again."""
    monkeypatch.setattr(settings, "oidc_auto_create", False)
    u = resolve_user_from_claims(db, _claims(sub="boss", groups=["tome-admins"]))
    assert u.role == "admin" and u.is_admin is True and u.auth_source == "oidc"
    # ...after which everybody else gets in with the mapped role.
    monkeypatch.setattr(settings, "oidc_auto_create", True)
    other = resolve_user_from_claims(db, _claims(sub="reader", email="r@example.test", groups=["tome-members"]))
    assert other.role == "member"
    demoted = resolve_user_from_claims(db, _claims(sub="boss", groups=[]))
    assert demoted.role == "guest" and demoted.is_admin is False


def test_first_admin_through_the_callback(client, db, no_admin_group, monkeypatch):
    """The whole HTTP path on an empty server: the callback hands out a
    sign-in that /auth/me reports as admin."""
    db.query(UserPermission).delete()
    db.query(User).delete()
    db.flush()

    class _FakeClient:
        async def authorize_access_token(self, request):
            return {"userinfo": _claims(sub="first", email="first@example.test", groups=[])}

    class _FakeOAuth:
        tome_oidc = _FakeClient()

    monkeypatch.setattr("backend.api.oidc.get_oauth", lambda: _FakeOAuth())
    r = client.get("/api/auth/oidc/callback", follow_redirects=False, headers={"Authorization": ""})
    assert r.status_code == 302 and "#token=" in r.headers["location"]
    token = r.headers["location"].split("#token=", 1)[1]
    me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"}).json()
    assert me["role"] == "admin" and me["is_admin"] is True


# ── The identity provider cannot be reached ───────────────────────────────────

def test_unreachable_provider_lands_on_the_sign_in_page(client, oidc_cfg, monkeypatch):
    class _DownClient:
        async def authorize_redirect(self, request, redirect_uri):
            raise ConnectionError("connection refused")

    class _FakeOAuth:
        tome_oidc = _DownClient()

    monkeypatch.setattr("backend.api.oidc.get_oauth", lambda: _FakeOAuth())
    monkeypatch.setattr(settings, "oidc_redirect_url", "https://tome.example.test/api/auth/oidc/callback")
    r = client.get("/api/auth/oidc/login", follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/login?sso_error=unreachable"


# ── Changing the password ─────────────────────────────────────────────────────

def test_password_change_works_without_the_flag(client, oidc_cfg):
    r = client.put("/api/auth/me/password", json={"current_password": "adminpass123", "new_password": "another-pass-1"})
    assert r.status_code == 204


def test_password_change_is_refused_and_tells_nothing(client, db, admin_user, sso_only):
    """Same answer for the right and a wrong current password, and the stored
    password stays what it was."""
    before = admin_user[0].hashed_password
    right = client.put("/api/auth/me/password", json={"current_password": "adminpass123", "new_password": "another-pass-1"})
    wrong = client.put("/api/auth/me/password", json={"current_password": "nope", "new_password": "another-pass-1"})
    assert right.status_code == wrong.status_code == 403 and right.json() == wrong.json()
    db.refresh(admin_user[0])
    assert admin_user[0].hashed_password == before


def test_a_pending_password_change_blocks_nothing(client, db, admin_user, sso_only):
    """Someone signed in from before the switch whose account still waits for
    its first password change: that change can never happen now, so it must
    not lock them out of the API or their devices."""
    admin_user[0].must_change_password = True
    db.commit()
    assert client.get("/api/books").status_code == 200


def test_a_pending_password_change_still_blocks_without_the_flag(client, db, admin_user, oidc_cfg):
    admin_user[0].must_change_password = True
    db.commit()
    assert client.get("/api/books").status_code == 403


# ── The start-up warning ──────────────────────────────────────────────────────

def test_lockout_warning_when_no_admin_is_linked(db, admin_user, sso_only):
    from backend.services.oidc import sso_only_lockout_warning
    assert "no admin account is linked" in sso_only_lockout_warning(db)
    admin_user[0].oidc_sub = "linked"
    db.commit()
    assert sso_only_lockout_warning(db) is None


def test_no_lockout_warning_on_an_empty_server_or_without_the_flag(db, oidc_cfg, monkeypatch):
    from backend.services.oidc import sso_only_lockout_warning
    assert sso_only_lockout_warning(db) is None          # flag off
    monkeypatch.setattr(settings, "oidc_only", True)
    assert sso_only_lockout_warning(db) is None          # nobody there yet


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
