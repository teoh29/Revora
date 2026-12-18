"""Dashboard, self-service projects and member management (FR03, FR06).
Membership checks are enforced on the server for every request (Table 7)."""
from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from .. import db
from ..models import ActivityLog, Asset, AssetVersion, Project, ProjectMember, User, new_uuid, now

bp = Blueprint("projects", __name__)

# Roles an Owner may give to other people. OWNER is never assignable through
# the form, so a project always has exactly one Owner (the creator).
ASSIGNABLE_ROLES = ("CONTRIBUTOR", "REVIEWER")


def require_role(project_id, *roles):
    """Return the membership or 404 (not 403) so project IDs cannot be probed."""
    m = (ProjectMember.query
         .join(Project, Project.project_id == ProjectMember.project_id)
         .filter(ProjectMember.project_id == project_id,
                 ProjectMember.user_id == current_user.user_id,
                 Project.archived_at.is_(None))  # archived projects are closed to everyone
         .first())
    if m is None or (roles and m.project_role not in roles):
        abort(404)
    return m


def log(project_id, action, **details):
    """Add an activity-log row to the current transaction (committed by the caller)."""
    db.session.add(ActivityLog(user_id=current_user.user_id, project_id=project_id,
                               action=action, details=details or None))


def get_target_member(project_id, membership_id):
    """Load a membership that belongs to this project, or 404."""
    m = ProjectMember.query.filter_by(membership_id=membership_id, project_id=project_id).first()
    if m is None:
        abort(404)
    return m


@bp.get("/")
@login_required
def dashboard():
    rows = (
        db.session.query(Project, ProjectMember.project_role)
        .join(ProjectMember, ProjectMember.project_id == Project.project_id)
        .filter(ProjectMember.user_id == current_user.user_id, Project.archived_at.is_(None))
        .order_by(Project.created_at.desc())
        .all()
    )
    # Approval progress (FR11): status of each asset's latest version, per project.
    progress = {}
    for project, _role in rows:
        counts = dict(
            db.session.query(AssetVersion.status, db.func.count())
            .join(Asset, (Asset.asset_id == AssetVersion.asset_id)
                  & (AssetVersion.version_number == Asset.latest_version_no))
            .filter(Asset.project_id == project.project_id, Asset.archived_at.is_(None))
            .group_by(AssetVersion.status).all()
        )
        progress[project.project_id] = {"total": sum(counts.values()),
                                        "approved": counts.get("APPROVED", 0),
                                        "pending": counts.get("PENDING_REVIEW", 0),
                                        "changes": counts.get("CHANGES_REQUESTED", 0)}
    return render_template("dashboard.html", rows=rows, progress=progress)


@bp.post("/projects")
@login_required
def create_project():
    name = request.form.get("project_name", "").strip()
    if not name:
        flash("Project name is required.")
        return redirect(url_for("projects.dashboard"))
    project = Project(project_name=name, description=request.form.get("description"), owner_id=current_user.user_id)
    db.session.add(project)
    db.session.flush()
    db.session.add(ProjectMember(project_id=project.project_id, user_id=current_user.user_id, project_role="OWNER"))
    log(project.project_id, "PROJECT_CREATED", project_name=name)
    db.session.commit()  # project, owner membership and log in one transaction
    return redirect(url_for("projects.view_project", project_id=project.project_id))


@bp.get("/projects/<project_id>")
@login_required
def view_project(project_id):
    membership = require_role(project_id)
    project = db.session.get(Project, project_id)
    members = (
        db.session.query(ProjectMember, User)
        .join(User, User.user_id == ProjectMember.user_id)
        .filter(ProjectMember.project_id == project_id)
        .order_by(ProjectMember.added_at)
        .all()
    )
    assets = (Asset.query.filter_by(project_id=project_id, archived_at=None)
              .order_by(Asset.created_at.desc()).all())
    latest = {}
    for a in assets:
        latest[a.asset_id] = (AssetVersion.query.filter_by(asset_id=a.asset_id)
                              .order_by(AssetVersion.version_number.desc()).first())
    pending = (db.session.query(AssetVersion, Asset, User)
               .join(Asset, Asset.asset_id == AssetVersion.asset_id)
               .join(User, User.user_id == AssetVersion.uploaded_by)
               .filter(Asset.project_id == project_id, Asset.archived_at.is_(None),
                       AssetVersion.status == "PENDING_REVIEW")
               .order_by(AssetVersion.updated_at).all())
    return render_template("project.html", project=project, role=membership.project_role,
                           members=members, assignable_roles=ASSIGNABLE_ROLES,
                           assets=assets, latest=latest, pending=pending,
                           can_upload=membership.project_role in ("OWNER", "CONTRIBUTOR"),
                           new_key=new_uuid())


@bp.post("/projects/<project_id>/archive")
@login_required
def archive_project(project_id):
    """Owner only (Table 7). The project is hidden from everyone, not deleted (FR03)."""
    require_role(project_id, "OWNER")
    project = db.session.get(Project, project_id)
    project.archived_at = now()
    log(project_id, "PROJECT_ARCHIVED")
    db.session.commit()
    flash(f"{project.project_name} was archived. Its data is kept but hidden.")
    return redirect(url_for("projects.dashboard"))


# ---------- Member management (Owner only) ----------

@bp.post("/projects/<project_id>/members")
@login_required
def add_member(project_id):
    require_role(project_id, "OWNER")
    email = request.form.get("email", "").strip().lower()
    role = request.form.get("project_role", "")
    back = redirect(url_for("projects.view_project", project_id=project_id))

    if role not in ASSIGNABLE_ROLES:
        flash("Choose Contributor or Reviewer.")
        return back
    user = User.query.filter_by(email=email).first()
    if user is None or not user.is_active:
        flash("No active registered user has that email. Ask them to register first.")
        return back
    if ProjectMember.query.filter_by(project_id=project_id, user_id=user.user_id).first():
        flash(f"{user.name} is already a member of this project.")
        return back

    db.session.add(ProjectMember(project_id=project_id, user_id=user.user_id, project_role=role))
    log(project_id, "MEMBER_ADDED", member_user_id=user.user_id, role=role)
    db.session.commit()
    flash(f"Added {user.name} as {role.title()}.")
    return back


@bp.post("/projects/<project_id>/members/<membership_id>/role")
@login_required
def change_role(project_id, membership_id):
    require_role(project_id, "OWNER")
    target = get_target_member(project_id, membership_id)
    new_role = request.form.get("project_role", "")
    back = redirect(url_for("projects.view_project", project_id=project_id))

    if target.project_role == "OWNER":
        flash("The Owner's role cannot be changed.")
        return back
    if new_role not in ASSIGNABLE_ROLES:
        flash("Choose Contributor or Reviewer.")
        return back
    if new_role != target.project_role:
        old_role = target.project_role
        target.project_role = new_role
        log(project_id, "MEMBER_ROLE_CHANGED", member_user_id=target.user_id, old=old_role, new=new_role)
        db.session.commit()
        flash(f"Role changed to {new_role.title()}.")
    return back


@bp.post("/projects/<project_id>/members/<membership_id>/remove")
@login_required
def remove_member(project_id, membership_id):
    require_role(project_id, "OWNER")
    target = get_target_member(project_id, membership_id)
    back = redirect(url_for("projects.view_project", project_id=project_id))

    if target.project_role == "OWNER":
        flash("The Owner cannot be removed from the project.")
        return back

    log(project_id, "MEMBER_REMOVED", member_user_id=target.user_id, role=target.project_role)
    db.session.delete(target)
    db.session.commit()
    flash("Member removed.")
    return back
