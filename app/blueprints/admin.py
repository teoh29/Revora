"""System administration (FR12). Only accounts with account_role SYSTEM_ADMIN
can open these pages; everyone else gets 404 so the pages are not advertised.

Make the first admin from the terminal (there is deliberately no web form
that can grant admin rights):
    flask --app run make-admin you@example.com
"""
from functools import wraps

import click
from flask import Blueprint, abort, flash, redirect, render_template, url_for
from flask_login import current_user, login_required

from .. import db
from ..models import ActivityLog, Project, ProjectMember, User, now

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
    projects = (db.session.query(Project, User)
                .join(User, User.user_id == Project.owner_id)
                .order_by(Project.created_at.desc()).all())
    activity = (db.session.query(ActivityLog, User, Project)
                .join(User, User.user_id == ActivityLog.user_id)
                .outerjoin(Project, Project.project_id == ActivityLog.project_id)
                .order_by(ActivityLog.log_id.desc()).limit(50).all())
    return render_template("admin.html", users=users, projects=projects,
                           member_counts=member_counts, activity=activity)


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


@bp.post("/projects/<project_id>/toggle-archive")
@admin_required
def toggle_archive(project_id):
    project = db.session.get(Project, project_id)
    if project is None:
        abort(404)
    project.archived_at = None if project.archived_at else now()
    log("PROJECT_ARCHIVED" if project.archived_at else "PROJECT_RESTORED", project_id)
    db.session.commit()
    flash(f"{project.project_name} is now {'archived' if project.archived_at else 'active again'}.")
    return redirect(url_for("admin.index"))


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
