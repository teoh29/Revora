"""T01 Functional workflow (Table 23): register, login, project, upload, search,
submit, review, approve. Checks the acceptance criteria of FR01-FR12 and the
Table 7 permission matrix on the server side."""
import io

from conftest import (Asset, AssetVersion, Project, Review, asset_named, count, in_app,
                      membership, png, user_by_email, versions_of)

from app import db


# ---------- FR01 User authentication ----------

def test_T01_FR01_register_login_logout(app):
    c = app.test_client()
    assert c.post("/auth/register", data={"name": "A", "email": "a@test.com", "password": "password123"}).status_code == 302
    assert c.post("/auth/login", data={"email": "a@test.com", "password": "password123"}).status_code == 302
    assert c.get("/").status_code == 200
    assert c.post("/auth/logout").status_code == 302
    assert c.get("/").status_code == 302  # back to the login page


def test_T01_FR01_duplicate_email_rejected(app, make_user):
    make_user("A", "a@test.com")
    r = app.test_client().post("/auth/register", data={"name": "B", "email": "A@test.com", "password": "password123"})
    assert r.status_code == 409


def test_T01_FR01_bad_login_gives_generic_message(app, make_user):
    make_user("A", "a@test.com")
    c = app.test_client()
    wrong_password = c.post("/auth/login", data={"email": "a@test.com", "password": "nope-nope"})
    unknown_email = c.post("/auth/login", data={"email": "x@test.com", "password": "password123"})
    assert wrong_password.status_code == unknown_email.status_code == 401
    assert b"Invalid email or password" in wrong_password.data
    assert b"Invalid email or password" in unknown_email.data


def test_T01_FR02_login_required(app):
    r = app.test_client().get("/")
    assert r.status_code == 302 and "/auth/login" in r.headers["Location"]


# ---------- FR03 Self-service projects and members ----------

def test_T01_FR03_creator_becomes_owner(app, make_user):
    u = make_user("A", "a@test.com")
    pid = u.create_project("Poster")
    assert membership(app, pid, "a@test.com").project_role == "OWNER"


def test_T01_FR03_owner_manages_members(team):
    app = team["owner"].app
    pid = team["pid"]
    m = membership(app, pid, "contributor@test.com")
    team["owner"].post(f"/projects/{pid}/members/{m.membership_id}/role", data={"project_role": "REVIEWER"})
    assert membership(app, pid, "contributor@test.com").project_role == "REVIEWER"
    team["owner"].post(f"/projects/{pid}/members/{m.membership_id}/remove")
    assert membership(app, pid, "contributor@test.com") is None


def test_T01_FR03_owner_cannot_be_removed_or_duplicated(team, make_user):
    app = team["owner"].app
    pid = team["pid"]
    owner_m = membership(app, pid, "owner@test.com")
    team["owner"].post(f"/projects/{pid}/members/{owner_m.membership_id}/remove")
    assert membership(app, pid, "owner@test.com").project_role == "OWNER"
    make_user("New", "new@test.com")
    team["owner"].add_member(pid, "new@test.com", "OWNER")  # OWNER is not assignable
    assert membership(app, pid, "new@test.com") is None


def test_T01_Table7_only_owner_manages_members(team, make_user):
    make_user("New", "new@test.com")
    for who in ("contributor", "reviewer"):
        r = team[who].add_member(team["pid"], "new@test.com", "CONTRIBUTOR")
        assert r.status_code == 404
    assert membership(team["owner"].app, team["pid"], "new@test.com") is None


def test_T01_FR03_owner_archives_project(team):
    app = team["owner"].app
    pid = team["pid"]
    assert team["contributor"].post(f"/projects/{pid}/archive").status_code == 404  # Owner only
    team["owner"].post(f"/projects/{pid}/archive")
    assert in_app(app, lambda: db.session.get(Project, pid).archived_at) is not None  # kept, not deleted
    assert team["reviewer"].get(f"/projects/{pid}").status_code == 404               # but hidden


# ---------- FR04 Asset management ----------

def test_T01_FR04_upload_creates_v1_draft(team):
    app = team["owner"].app
    team["contributor"].upload_new(team["pid"], "Poster", png("hello"))
    asset = asset_named(app, "Poster")
    (v1,) = versions_of(app, asset.asset_id)
    assert (v1.version_number, v1.status, v1.file_size) == (1, "DRAFT", len(png("hello")))
    assert v1.s3_version_id and len(v1.sha256) == 64


def test_T01_FR04_invalid_files_rejected(team):
    app = team["owner"].app
    team["owner"].upload_new(team["pid"], "Bad type", png(), filename="notes.txt")
    team["owner"].upload_new(team["pid"], "Empty", b"", filename="empty.png")
    assert count(app, Asset) == 0


def test_T01_FR04_size_limit(team):
    app = team["owner"].app
    too_big = b"\x89PNG" + b"0" * (1024 * 1024 + 10)  # above the 1 MB test limit
    r = team["owner"].upload_new(team["pid"], "Huge", too_big)
    assert r.status_code == 302
    assert count(app, Asset) == 0


def test_T01_FR04_download_and_preview(team):
    app = team["owner"].app
    content = png("exact bytes")
    team["owner"].upload_new(team["pid"], "Poster", content)
    a = asset_named(app, "Poster")
    (v1,) = versions_of(app, a.asset_id)
    base = f"/projects/{team['pid']}/assets/{a.asset_id}/versions/{v1.version_id}"
    d = team["reviewer"].get(base + "/download")
    assert d.status_code == 200 and d.get_data() == content
    assert d.headers["Content-Disposition"].startswith("attachment")
    p = team["reviewer"].get(base + "/preview")
    assert p.status_code == 200 and p.headers["Content-Disposition"].startswith("inline")


def test_T01_FR04_owner_archives_asset(team):
    app = team["owner"].app
    team["owner"].upload_new(team["pid"], "Old poster")
    a = asset_named(app, "Old poster")
    assert team["contributor"].post(f"/projects/{team['pid']}/assets/{a.asset_id}/archive").status_code == 404
    team["owner"].post(f"/projects/{team['pid']}/assets/{a.asset_id}/archive")
    assert asset_named(app, "Old poster").archived_at is not None  # kept, not deleted
    team["owner"].get("/")  # show (and clear) the "was archived" message first
    assert b"Old poster" not in team["owner"].get(f"/projects/{team['pid']}").data  # hidden
    assert team["owner"].get(f"/projects/{team['pid']}/assets/{a.asset_id}").status_code == 404


def test_T01_Table7_reviewer_cannot_upload(team):
    r = team["reviewer"].upload_new(team["pid"], "Sneaky")
    assert r.status_code == 404
    assert count(team["owner"].app, Asset) == 0


# ---------- FR05 Search and filtering ----------

def test_T01_FR05_search_by_name_and_filters(team):
    app = team["owner"].app
    team["owner"].upload_new(team["pid"], "Main Poster", png("a"))
    team["owner"].upload_new(team["pid"], "Event Flyer", png("b"), filename="flyer.pdf")
    html = team["reviewer"].get("/search?q=poster").data
    assert b"Main Poster" in html and b"Event Flyer" not in html
    html = team["reviewer"].get("/search?type=PDF").data
    assert b"Event Flyer" in html and b"Main Poster" not in html
    html = team["reviewer"].get(f"/search?project={team['pid']}&status=DRAFT").data
    assert b"Main Poster" in html and b"Event Flyer" in html


def test_T01_FR05_search_only_shows_my_projects(team, make_user):
    team["owner"].upload_new(team["pid"], "Secret Poster")
    outsider = make_user("Out", "out@test.com")
    html = outsider.get("/search?q=poster").data
    assert b"Secret Poster" not in html
    html = outsider.get(f"/search?project={team['pid']}").data  # guessing a project ID does not help
    assert b"Secret Poster" not in html


# ---------- FR07 Versioning ----------

def test_T01_FR07_new_version_keeps_old(team):
    app = team["owner"].app
    team["owner"].upload_new(team["pid"], "Poster", png("one"))
    a = asset_named(app, "Poster")
    team["owner"].upload_version(team["pid"], a.asset_id, png("two"))
    v1, v2 = versions_of(app, a.asset_id)
    assert (v1.version_number, v2.version_number) == (1, 2)
    assert v1.sha256 != v2.sha256
    assert team["owner"].download(team["pid"], a.asset_id, v1.version_id).get_data() == png("one")


def test_T01_FR07_new_version_must_match_type(team):
    app = team["owner"].app
    team["owner"].upload_new(team["pid"], "Poster")
    a = asset_named(app, "Poster")
    team["owner"].upload_version(team["pid"], a.asset_id, b"%PDF-1.4", filename="poster.pdf")
    assert len(versions_of(app, a.asset_id)) == 1


# ---------- FR09 / FR10 Review and approval ----------

def _uploaded_by_contributor(team, name="Poster"):
    app = team["owner"].app
    team["contributor"].upload_new(team["pid"], name)
    a = asset_named(app, name)
    return a, versions_of(app, a.asset_id)[-1]


def test_T01_FR09_FR10_submit_and_approve(team):
    app = team["owner"].app
    a, v = _uploaded_by_contributor(team)
    team["contributor"].submit(team["pid"], a.asset_id, v.version_id)
    assert versions_of(app, a.asset_id)[-1].status == "PENDING_REVIEW"
    team["reviewer"].review(team["pid"], a.asset_id, v.version_id, "APPROVED")
    assert versions_of(app, a.asset_id)[-1].status == "APPROVED"
    r = in_app(app, lambda: Review.query.one())
    assert r.decision == "APPROVED" and r.reviewer_id == user_by_email(app, "reviewer@test.com").user_id
    assert r.reviewed_at is not None


def test_T01_FR09_request_changes_needs_feedback(team):
    app = team["owner"].app
    a, v = _uploaded_by_contributor(team)
    team["contributor"].submit(team["pid"], a.asset_id, v.version_id)
    team["reviewer"].review(team["pid"], a.asset_id, v.version_id, "CHANGES_REQUESTED", "")
    assert versions_of(app, a.asset_id)[-1].status == "PENDING_REVIEW"  # refused without feedback
    team["reviewer"].review(team["pid"], a.asset_id, v.version_id, "CHANGES_REQUESTED", "Bigger logo")
    assert versions_of(app, a.asset_id)[-1].status == "CHANGES_REQUESTED"
    assert in_app(app, lambda: Review.query.one().feedback) == "Bigger logo"


def test_T01_FR09_withdraw_back_to_draft(team):
    app = team["owner"].app
    a, v = _uploaded_by_contributor(team)
    team["contributor"].submit(team["pid"], a.asset_id, v.version_id)
    team["contributor"].withdraw(team["pid"], a.asset_id, v.version_id)
    assert versions_of(app, a.asset_id)[-1].status == "DRAFT"


def test_T01_Table7_submit_and_withdraw_own_upload_only(team):
    app = team["owner"].app
    a, v = _uploaded_by_contributor(team)
    team["owner"].submit(team["pid"], a.asset_id, v.version_id)  # Owner, but not the uploader
    assert versions_of(app, a.asset_id)[-1].status == "DRAFT"
    team["contributor"].submit(team["pid"], a.asset_id, v.version_id)
    team["owner"].withdraw(team["pid"], a.asset_id, v.version_id)
    assert versions_of(app, a.asset_id)[-1].status == "PENDING_REVIEW"


def test_T01_FR10_no_self_approval(team):
    app = team["owner"].app
    team["owner"].upload_new(team["pid"], "Owner poster")
    a = asset_named(app, "Owner poster")
    v = versions_of(app, a.asset_id)[-1]
    team["owner"].submit(team["pid"], a.asset_id, v.version_id)
    team["owner"].review(team["pid"], a.asset_id, v.version_id, "APPROVED")  # own upload
    assert versions_of(app, a.asset_id)[-1].status == "PENDING_REVIEW"
    assert count(app, Review) == 0
    team["reviewer"].review(team["pid"], a.asset_id, v.version_id, "APPROVED")  # someone else
    assert versions_of(app, a.asset_id)[-1].status == "APPROVED"


def test_T01_Table7_contributor_cannot_approve(team, make_user):
    app = team["owner"].app
    second = make_user("Ben", "ben@test.com")
    team["owner"].add_member(team["pid"], second.email, "CONTRIBUTOR")
    a, v = _uploaded_by_contributor(team)
    team["contributor"].submit(team["pid"], a.asset_id, v.version_id)
    r = second.review(team["pid"], a.asset_id, v.version_id, "APPROVED")
    assert r.status_code == 404
    assert versions_of(app, a.asset_id)[-1].status == "PENDING_REVIEW"


def test_T01_FR10_second_decision_is_rejected(team):
    """Two reviewers acting on the same version: only the first decision counts."""
    app = team["owner"].app
    a, v = _uploaded_by_contributor(team)
    team["contributor"].submit(team["pid"], a.asset_id, v.version_id)
    team["reviewer"].review(team["pid"], a.asset_id, v.version_id, "APPROVED")
    team["owner"].review(team["pid"], a.asset_id, v.version_id, "CHANGES_REQUESTED", "late click")
    assert versions_of(app, a.asset_id)[-1].status == "APPROVED"
    assert count(app, Review) == 1


def test_T01_FR10_new_version_not_auto_approved(team):
    app = team["owner"].app
    a, v = _uploaded_by_contributor(team)
    team["contributor"].submit(team["pid"], a.asset_id, v.version_id)
    team["reviewer"].review(team["pid"], a.asset_id, v.version_id, "APPROVED")
    team["contributor"].upload_version(team["pid"], a.asset_id, png("v2"))
    assert versions_of(app, a.asset_id)[-1].status == "DRAFT"


# ---------- FR11 Dashboard / FR12 Administration ----------

def test_T01_FR11_dashboard_progress(team):
    app = team["owner"].app
    a, v = _uploaded_by_contributor(team, "Approved one")
    team["contributor"].submit(team["pid"], a.asset_id, v.version_id)
    team["reviewer"].review(team["pid"], a.asset_id, v.version_id, "APPROVED")
    _uploaded_by_contributor(team, "Draft one")
    html = team["owner"].get("/").data
    assert b"(50%)" in html  # 1 of 2 assets approved


def test_T01_FR12_admin_only(team):
    app = team["owner"].app
    assert team["owner"].get("/admin/").status_code == 404  # an Owner is not an admin

    def promote():
        u = user_by_email(app, "owner@test.com")
        db.session.get(type(u), u.user_id).account_role = "SYSTEM_ADMIN"
        db.session.commit()
    in_app(app, promote)
    html = team["owner"].get("/admin/").data
    assert b"Storage statistics" in html and b"Recent activity" in html


def test_T01_FR12_admin_disables_account(team):
    app = team["owner"].app

    def promote():
        u = user_by_email(app, "owner@test.com")
        db.session.get(type(u), u.user_id).account_role = "SYSTEM_ADMIN"
        db.session.commit()
    in_app(app, promote)
    target = user_by_email(app, "reviewer@test.com")
    team["owner"].post(f"/admin/users/{target.user_id}/toggle")
    assert team["reviewer"].get("/").status_code == 302  # logged out on the next request
    r = app.test_client().post("/auth/login", data={"email": "reviewer@test.com", "password": "password123"})
    assert r.status_code == 401


def test_T01_FR05_empty_search_shows_recent(team, make_user):
    team["owner"].upload_new(team["pid"], "Fresh Poster")
    html = team["reviewer"].get("/search").data
    assert b"Recently updated" in html and b"Fresh Poster" in html
    team["reviewer"].get("/search?q=fresh")
    html = team["reviewer"].get("/search").data
    assert b"Recent searches" in html and b"fresh" in html
    outsider = make_user("Out", "out@test.com")
    assert b"Fresh Poster" not in outsider.get("/search").data  # only my projects
