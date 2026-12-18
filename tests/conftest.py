"""Shared test setup.

Every test gets a brand-new app with its own temporary SQLite database and
upload folder (pytest's tmp_path), so tests never touch revora-local.db or
local_uploads/ and never affect each other.
"""
import io
import uuid

import pytest

from app import create_app, db
from app.models import Asset, AssetVersion, Project, ProjectMember, Review, User

PASSWORD = "password123"


@pytest.fixture
def app(tmp_path):
    app = create_app({
        "TESTING": True,
        "SECRET_KEY": "test-only",
        "SQLALCHEMY_DATABASE_URI": "sqlite:///" + str(tmp_path / "test.db"),
        "SQLALCHEMY_ENGINE_OPTIONS": {},
        "S3_BUCKET": "",                      # use LocalStorage, never real S3
        "LOCAL_UPLOAD_DIR": str(tmp_path / "uploads"),
        "SIMULATE_CRASH": "",                 # tests switch this on when needed
        "SESSION_COOKIE_SECURE": False,       # the test client uses plain http
        "MAX_CONTENT_LENGTH": 1024 * 1024,    # 1 MB, so the size limit is quick to test
        "CSRF_ENABLED": False,                # switched on in test_security.py
    })
    yield app
    with app.app_context():
        db.session.remove()
        db.engine.dispose()


def png(text="v1"):
    """A small fake PNG (the app checks the extension, size and SHA-256)."""
    return b"\x89PNG\r\n\x1a\n" + text.encode() * 50


def new_key():
    return str(uuid.uuid4())


class User_:
    """A logged-in browser session for one user, with shortcuts for app actions."""

    def __init__(self, app, name, email):
        self.app = app
        self.email = email
        self.c = app.test_client()
        r = self.c.post("/auth/register", data={"name": name, "email": email, "password": PASSWORD})
        assert r.status_code == 302, "registration failed"
        r = self.c.post("/auth/login", data={"email": email, "password": PASSWORD})
        assert r.status_code == 302, "login failed"

    # plain requests
    def get(self, url, **kw):
        return self.c.get(url, **kw)

    def post(self, url, **kw):
        return self.c.post(url, **kw)

    # project actions
    def create_project(self, name):
        r = self.post("/projects", data={"project_name": name})
        assert r.status_code == 302
        return r.headers["Location"].rstrip("/").split("/")[-1]

    def add_member(self, project_id, email, role):
        return self.post(f"/projects/{project_id}/members", data={"email": email, "project_role": role})

    # asset actions
    def upload_new(self, project_id, name, content=None, filename="poster.png", key=None):
        data = {"asset_name": name, "idempotency_key": key or new_key(),
                "file": (io.BytesIO(content if content is not None else png()), filename)}
        return self.post(f"/projects/{project_id}/assets", data=data, content_type="multipart/form-data")

    def upload_version(self, project_id, asset_id, content, filename="poster.png", key=None):
        data = {"idempotency_key": key or new_key(), "file": (io.BytesIO(content), filename)}
        return self.post(f"/projects/{project_id}/assets/{asset_id}/versions", data=data,
                         content_type="multipart/form-data")

    def restore(self, project_id, asset_id, version_id, key=None):
        return self.post(f"/projects/{project_id}/assets/{asset_id}/versions/{version_id}/restore",
                         data={"idempotency_key": key or new_key()})

    def download(self, project_id, asset_id, version_id):
        return self.get(f"/projects/{project_id}/assets/{asset_id}/versions/{version_id}/download")

    # review actions
    def submit(self, project_id, asset_id, version_id):
        return self.post(f"/projects/{project_id}/assets/{asset_id}/versions/{version_id}/submit")

    def withdraw(self, project_id, asset_id, version_id):
        return self.post(f"/projects/{project_id}/assets/{asset_id}/versions/{version_id}/withdraw")

    def review(self, project_id, asset_id, version_id, decision, feedback=""):
        return self.post(f"/projects/{project_id}/assets/{asset_id}/versions/{version_id}/review",
                         data={"decision": decision, "feedback": feedback})


@pytest.fixture
def make_user(app):
    def _make(name, email):
        return User_(app, name, email)
    return _make


@pytest.fixture
def team(app, make_user):
    """Owner, Contributor and Reviewer in one project: the usual demo setup."""
    owner = make_user("Enyi", "owner@test.com")
    contributor = make_user("Alex", "contributor@test.com")
    reviewer = make_user("Sarah", "reviewer@test.com")
    pid = owner.create_project("Club Poster Campaign")
    assert owner.add_member(pid, contributor.email, "CONTRIBUTOR").status_code == 302
    assert owner.add_member(pid, reviewer.email, "REVIEWER").status_code == 302
    return {"owner": owner, "contributor": contributor, "reviewer": reviewer, "pid": pid}


# ---------- database look-ups (fresh query each time) ----------

def in_app(app, fn):
    with app.app_context():
        return fn()


def asset_named(app, name):
    return in_app(app, lambda: Asset.query.filter_by(asset_name=name).first())


def versions_of(app, asset_id):
    return in_app(app, lambda: AssetVersion.query.filter_by(asset_id=asset_id)
                  .order_by(AssetVersion.version_number).all())


def count(app, model, **filters):
    return in_app(app, lambda: model.query.filter_by(**filters).count())


def user_by_email(app, email):
    return in_app(app, lambda: User.query.filter_by(email=email).first())


def membership(app, project_id, email):
    def q():
        u = User.query.filter_by(email=email).first()
        return ProjectMember.query.filter_by(project_id=project_id, user_id=u.user_id).first()
    return in_app(app, q)


__all__ = ["png", "new_key", "in_app", "asset_named", "versions_of", "count", "user_by_email",
           "membership", "Asset", "AssetVersion", "Project", "ProjectMember", "Review", "User"]
