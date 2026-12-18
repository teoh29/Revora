"""Asset search and filtering (FR05). Results only ever come from projects the user is a
member of, so search can never reveal another team's assets."""
from flask import Blueprint, render_template, request, session
from flask_login import current_user, login_required

from .. import db
from ..models import VERSION_STATES, Asset, AssetVersion, Project, ProjectMember

bp = Blueprint("search", __name__)

# Filter label -> stored extensions (jpg and jpeg are the same type).
FILE_TYPES = {"PDF": ("pdf",), "PNG": ("png",), "JPEG": ("jpg", "jpeg")}


def like_pattern(text):
    """Escape LIKE wildcards so a search for '50%' means the text '50%'."""
    text = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{text}%"


@bp.get("/search")
@login_required
def search():
    my_projects = (db.session.query(Project)
                   .join(ProjectMember, (ProjectMember.project_id == Project.project_id)
                         & (ProjectMember.user_id == current_user.user_id))
                   .filter(Project.archived_at.is_(None))
                   .order_by(Project.project_name).all())
    my_project_ids = {p.project_id for p in my_projects}

    q = request.args.get("q", "").strip()[:100]
    status = request.args.get("status", "")
    project_id = request.args.get("project", "")
    file_type = request.args.get("type", "")
    if status not in VERSION_STATES:
        status = ""
    if project_id not in my_project_ids:
        project_id = ""  # can never filter into a project you don't belong to
    if file_type not in FILE_TYPES:
        file_type = ""

    results = []
    searched = bool(q or status or project_id or file_type)
    if searched and my_project_ids:
        query = (
            db.session.query(Asset, Project, AssetVersion)
            .join(Project, Project.project_id == Asset.project_id)
            .outerjoin(AssetVersion, (AssetVersion.asset_id == Asset.asset_id)
                       & (AssetVersion.version_number == Asset.latest_version_no))
            .filter(Asset.project_id.in_(my_project_ids), Asset.archived_at.is_(None))
        )
        if q:
            query = query.filter(Asset.asset_name.ilike(like_pattern(q), escape="\\"))
        if status:
            query = query.filter(AssetVersion.status == status)
        if project_id:
            query = query.filter(Asset.project_id == project_id)
        if file_type:
            query = query.filter(Asset.file_type.in_(FILE_TYPES[file_type]))
        results = query.order_by(Asset.asset_name).limit(50).all()

    # Remember the last 5 different searches for this user (kept in the session).
    if q:
        recent_q = [x for x in session.get("recent_searches", []) if x.lower() != q.lower()]
        session["recent_searches"] = ([q] + recent_q)[:5]

    # Before any search: show the most recently updated assets in my projects.
    recent = []
    if not searched and my_project_ids:
        last_change = db.func.coalesce(AssetVersion.updated_at, Asset.created_at)
        recent = (
            db.session.query(Asset, Project, AssetVersion)
            .join(Project, Project.project_id == Asset.project_id)
            .outerjoin(AssetVersion, (AssetVersion.asset_id == Asset.asset_id)
                       & (AssetVersion.version_number == Asset.latest_version_no))
            .filter(Asset.project_id.in_(my_project_ids), Asset.archived_at.is_(None))
            .order_by(last_change.desc())
            .limit(8).all()
        )

    return render_template("search.html", q=q, status=status, states=VERSION_STATES,
                           project_id=project_id, projects=my_projects,
                           file_type=file_type, file_types=FILE_TYPES,
                           searched=searched, results=results, recent=recent,
                           recent_searches=session.get("recent_searches", []))
