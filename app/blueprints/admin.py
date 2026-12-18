"""System administration (FR12, Table 7): disable accounts, view activity logs
and storage statistics. Only accounts with account_role SYSTEM_ADMIN can open
these pages; everyone else gets 404 so the pages are not advertised.
An admin has NO project access unless added as a member, so archiving is the
Owner's job, not the admin's.

Make the first admin from the terminal (there is deliberately no web form
that can grant admin rights):
    flask --app run make-admin you@example.com

Run reconciliation from the terminal (on EC2 a timer runs this every 10 min):
    flask --app run reconcile                  # rows stuck > 15 minutes
    flask --app run reconcile --older-than 0   # testing: check every stuck row
    flask --app run reconcile --dry-run        # report only, change nothing
"""
from functools import wraps

import click
from flask import Blueprint, abort, flash, redirect, render_template, url_for
from flask_login import current_user, login_required

from .. import db
from ..models import ActivityLog, Asset, AssetVersion, Project, ProjectMember, User
from ..services import reconcile as reconcile_job

bp = Blueprint("admin", __name__, url_prefix="/admin", cli_group=None)


def admin_required(view):
    @wraps(view)
    @login_required
    def wrapper(*args, **kwargs):
        if current_user.account_role != "SYSTEM_ADMIN":
            abort(404)
        return view(*args, **kwargs)
    return wrapper


def log(action, project_id=None, **details):
    db.session.add(ActivityLog(user_id=current_user.user_id, project_id=project_id,
                               action=action, details=details or None))


@bp.get("/")
@admin_required
def index():
    users = User.query.order_by(User.created_at).all()
    member_counts = dict(db.session.query(ProjectMember.project_id, db.func.count())
                         .group_by(ProjectMember.project_id).all())
    # Storage statistics per project: number of assets, versions and bytes stored.
    storage_rows = (db.session.query(Project, User,
                                     db.func.count(db.distinct(Asset.asset_id)),
                                     db.func.count(AssetVersion.version_id),
                                     db.func.coalesce(db.func.sum(AssetVersion.file_size), 0))
                    .join(User, User.user_id == Project.owner_id)
                    .outerjoin(Asset, Asset.project_id == Project.project_id)
                    .outerjoin(AssetVersion, AssetVersion.asset_id == Asset.asset_id)
                    .group_by(Project.project_id, User.user_id)
                    .order_by(Project.created_at.desc()).all())
    totals = {
        "users": len(users),
        "projects": len(storage_rows),
        "assets": Asset.query.count(),
        "versions": AssetVersion.query.count(),
        "bytes": db.session.query(db.func.coalesce(db.func.sum(AssetVersion.file_size), 0)).scalar(),
        "by_status": dict(db.session.query(AssetVersion.status, db.func.count())
                          .group_by(AssetVersion.status).all()),
    }
    activity = (db.session.query(ActivityLog, User, Project)
                .join(User, User.user_id == ActivityLog.user_id)
                .outerjoin(Project, Project.project_id == ActivityLog.project_id)
                .order_by(ActivityLog.log_id.desc()).limit(50).all())
    return render_template("admin.html", users=users, storage_rows=storage_rows,
                           member_counts=member_counts, totals=totals, activity=activity)


@bp.post("/users/<user_id>/toggle")
@admin_required
def toggle_user(user_id):
    user = db.session.get(User, user_id)
    if user is None:
        abort(404)
    if user.user_id == current_user.user_id:
        flash("You cannot deactivate your own account.")
        return redirect(url_for("admin.index"))
    user.is_active_flag = not user.is_active_flag
    log("USER_ACTIVATED" if user.is_active_flag else "USER_DEACTIVATED", target_user_id=user.user_id)
    db.session.commit()
    flash(f"{user.name} is now {'active' if user.is_active_flag else 'deactivated'}.")
    return redirect(url_for("admin.index"))


@bp.post("/reconcile")
@admin_required
def reconcile_now():
    """Run the job from the admin page, for the live demo."""
    result = reconcile_job.run()
    log("RECONCILE_RUN", completed=len(result["completed"]), failed=len(result["failed"]),
        orphans=len(result["orphans"]))
    db.session.commit()
    flash(format_summary(result))
    return redirect(url_for("admin.index"))


def format_summary(r):
    if not r["locked"]:
        return r["errors"][0]
    parts = [f"Checked {r['checked']} stuck upload(s)",
             f"completed {len(r['completed'])}", f"marked failed {len(r['failed'])}",
             f"orphan files {len(r['orphans'])}"]
    text = ", ".join(parts) + "."
    if r["errors"]:
        text += " Problems: " + "; ".join(r["errors"])
    return text


@bp.cli.command("reconcile")
@click.option("--older-than", "older_than", type=int, default=None,
              help="Minutes an upload must be stuck before it is checked (default from config: 15).")
@click.option("--dry-run", is_flag=True, help="Report only; change nothing.")
def reconcile_cli(older_than, dry_run):
    """Repair uploads stuck in UPLOADING (S3-RDS consistency)."""
    r = reconcile_job.run(older_than_minutes=older_than, dry_run=dry_run)
    click.echo(("[DRY RUN] " if dry_run else "") + format_summary(r))
    for label in r["completed"]:
        click.echo(f"  completed -> DRAFT : {label}")
    for label in r["failed"]:
        click.echo(f"  no file   -> FAILED: {label}")
    for label in r["orphans"]:
        click.echo(f"  orphan (kept, not deleted): {label}")


@bp.cli.command("make-admin")
@click.argument("email")
def make_admin(email):
    """Give an existing account the SYSTEM_ADMIN role."""
    user = User.query.filter_by(email=email.strip().lower()).first()
    if user is None:
        click.echo(f"No account with email {email}. Register it in the app first.")
        return
    user.account_role = "SYSTEM_ADMIN"
    db.session.commit()
    click.echo(f"{user.name} <{user.email}> is now a System Admin.")
