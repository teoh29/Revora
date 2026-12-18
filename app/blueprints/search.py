"""Asset search (FR11). Results only ever come from projects the user is a
member of, so search can never reveal another team's assets."""
from flask import Blueprint, render_template, request
from flask_login import current_user, login_required

from .. import db
from ..models import VERSION_STATES, Asset, AssetVersion, Project, ProjectMember

bp = Blueprint("search", __name__)


def like_pattern(text):
    """Escape LIKE wildcards so a search for '50%' means the text '50%'."""
    text = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{text}%"


@bp.get("/search")
@login_required
def search():
    q = request.args.get("q", "").strip()[:100]
    status = request.args.get("status", "")
    if status not in VERSION_STATES:
        status = ""

    results = []
    if q or status:
        query = (
            db.session.query(Asset, Project, AssetVersion)
            .join(Project, Project.project_id == Asset.project_id)
            .join(ProjectMember, (ProjectMember.project_id == Project.project_id)
                  & (ProjectMember.user_id == current_user.user_id))
            .outerjoin(AssetVersion, (AssetVersion.asset_id == Asset.asset_id)
                       & (AssetVersion.version_number == Asset.latest_version_no))
            .filter(Project.archived_at.is_(None), Asset.archived_at.is_(None))
        )
        if q:
            query = query.filter(Asset.asset_name.ilike(like_pattern(q), escape="\\"))
        if status:
            query = query.filter(AssetVersion.status == status)
        results = query.order_by(Asset.asset_name).limit(50).all()

    return render_template("search.html", q=q, status=status, states=VERSION_STATES, results=results)
