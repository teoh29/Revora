"""Security hardening checks: CSRF tokens, login rate limit and the
SECRET_KEY guard for production."""
import re

import pytest

from app import create_app

TOKEN = re.compile(rb'name="csrf_token" value="([^"]+)"')


def test_SEC_csrf_rejects_post_without_token(app, make_user):
    make_user("A", "a@test.com")
    app.config["CSRF_ENABLED"] = True
    c = app.test_client()
    r = c.post("/auth/login", data={"email": "a@test.com", "password": "password123"})
    assert r.status_code == 400  # forged form: no token


def test_SEC_csrf_accepts_post_with_token(app, make_user):
    make_user("A", "a@test.com")
    app.config["CSRF_ENABLED"] = True
    c = app.test_client()
    page = c.get("/auth/login").data
    token = TOKEN.search(page).group(1).decode()
    r = c.post("/auth/login", data={"email": "a@test.com", "password": "password123", "csrf_token": token})
    assert r.status_code == 302  # logged in


def test_SEC_csrf_rejects_wrong_token(app, make_user):
    make_user("A", "a@test.com")
    app.config["CSRF_ENABLED"] = True
    c = app.test_client()
    c.get("/auth/login")
    r = c.post("/auth/login", data={"email": "a@test.com", "password": "password123", "csrf_token": "guessed"})
    assert r.status_code == 400


def test_SEC_every_form_has_a_token(team):
    """Every POST form on the main pages carries the hidden token."""
    team["owner"].upload_new(team["pid"], "Poster")
    pages = ["/", f"/projects/{team['pid']}"]
    for url in pages:
        html = team["owner"].get(url).data.decode()
        forms = re.findall(r'<form\b[^>]*method="post"[^>]*>(.{0,200})', html, flags=re.S)
        assert forms, url
        for body in forms:
            assert 'name="csrf_token"' in body, url


def test_SEC_login_rate_limit(app, make_user):
    make_user("A", "a@test.com")
    c = app.test_client()
    limit = app.config["LOGIN_MAX_FAILURES"]
    for _ in range(limit):
        assert c.post("/auth/login", data={"email": "a@test.com", "password": "wrong-pass"}).status_code == 401
    # Locked now: even the right password is refused until the window passes.
    r = c.post("/auth/login", data={"email": "a@test.com", "password": "password123"})
    assert r.status_code == 429
    assert b"Too many failed attempts" in r.data


def test_SEC_successful_login_resets_counter(app, make_user):
    make_user("A", "a@test.com")
    c = app.test_client()
    for _ in range(app.config["LOGIN_MAX_FAILURES"] - 1):
        c.post("/auth/login", data={"email": "a@test.com", "password": "wrong-pass"})
    assert c.post("/auth/login", data={"email": "a@test.com", "password": "password123"}).status_code == 302
    c.post("/auth/logout")
    assert c.post("/auth/login", data={"email": "a@test.com", "password": "wrong-pass"}).status_code == 401


def test_SEC_production_requires_secret_key(monkeypatch, tmp_path):
    monkeypatch.setenv("FLASK_ENV", "production")
    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        create_app({"SECRET_KEY": "dev-only-not-secret",
                    "SQLALCHEMY_DATABASE_URI": "sqlite:///" + str(tmp_path / "x.db")})
