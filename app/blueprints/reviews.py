"""Review workflow (FR09, FR10) following the version state machine (Figure 6).

    DRAFT --submit--> PENDING_REVIEW --approve--> APPROVED
                          |   \\--request changes--> CHANGES_REQUESTED
                          \\--withdraw--> DRAFT

Rules enforced on the server:
* Owners and Contributors submit or withdraw only their OWN upload, and only
  the latest DRAFT version can be submitted (Table 7).
* Only Reviewers and Owners decide, and never on a version they uploaded
  themselves (no self-approval).
* "Request changes" needs written feedback.
* Every transition is a conditional UPDATE ... WHERE status = <expected>.
  If two reviewers click at the same moment, only the first UPDATE matches a
  row; the second sees rowcount 0 and is told the version already changed.
  The REVIEWS row is written in the same transaction as the status change.
"""
from flask import Blueprint, abort, flash, redirect, request, url_for
from flask_login import current_user, login_required

from .. import db
from ..models import ActivityLog, Asset, AssetVersion, Review, now
from .projects import require_role

bp = Blueprint("reviews", __name__)

SUBMIT_ROLES = ("OWNER", "CONTRIBUTOR")
REVIEW_ROLES = ("OWNER", "REVIEWER")
DECISIONS = ("APPROVED", "CHANGES_REQUESTED")


def load(project_id, asset_id, version_id):
    asset = Asset.query.filter_by(asset_id=asset_id, project_id=project_id, archived_at=None).first()
    version = AssetVersion.query.filter_by(version_id=version_id, asset_id=asset_id).first()
    if asset is None or version is None:
        abort(404)
    return asset, version


def transition(version_id, expected, new_status):
    """Conditional status change. Returns True only if this request won."""
    rows = (AssetVersion.query
            .filter_by(version_id=version_id, status=expected)
            .update({"status": new_status, "updated_at": now()}, synchronize_session=False))
    return rows == 1


def log(project_id, asset_id, action, **details):
    db.session.add(ActivityLog(user_id=current_user.user_id, project_id=project_id,
                               asset_id=asset_id, action=action, details=details or None))


def back_to(project_id, asset_id):
    return redirect(url_for("assets.view_asset", project_id=project_id, asset_id=asset_id))


@bp.post("/projects/<project_id>/assets/<asset_id>/versions/<version_id>/submit")
@login_required
def submit(project_id, asset_id, version_id):
    require_role(project_id, *SUBMIT_ROLES)
    asset, version = load(project_id, asset_id, version_id)
    if version.uploaded_by != current_user.user_id:
        flash("You can only submit versions you uploaded.")
        return back_to(project_id, asset_id)
    if version.version_number != asset.latest_version_no:
        flash("Only the latest version can be submitted for review.")
        return back_to(project_id, asset_id)

    if not transition(version_id, "DRAFT", "PENDING_REVIEW"):
        db.session.rollback()
        flash("Only a Draft version can be submitted.")
        return back_to(project_id, asset_id)
    log(project_id, asset_id, "REVIEW_SUBMITTED", version_number=version.version_number)
    db.session.commit()
    flash(f"v{version.version_number} submitted for review.")
    return back_to(project_id, asset_id)


@bp.post("/projects/<project_id>/assets/<asset_id>/versions/<version_id>/withdraw")
@login_required
def withdraw(project_id, asset_id, version_id):
    require_role(project_id, *SUBMIT_ROLES)
    asset, version = load(project_id, asset_id, version_id)
    if version.uploaded_by != current_user.user_id:
        flash("You can only withdraw versions you uploaded.")
        return back_to(project_id, asset_id)

    if not transition(version_id, "PENDING_REVIEW", "DRAFT"):
        db.session.rollback()
        flash("This version is no longer waiting for review.")
        return back_to(project_id, asset_id)
    log(project_id, asset_id, "REVIEW_WITHDRAWN", version_number=version.version_number)
    db.session.commit()
    flash(f"v{version.version_number} withdrawn back to Draft.")
    return back_to(project_id, asset_id)


@bp.post("/projects/<project_id>/assets/<asset_id>/versions/<version_id>/review")
@login_required
def decide(project_id, asset_id, version_id):
    require_role(project_id, *REVIEW_ROLES)
    asset, version = load(project_id, asset_id, version_id)
    decision = request.form.get("decision", "")
    feedback = request.form.get("feedback", "").strip()

    if decision not in DECISIONS:
        abort(400)
    if version.uploaded_by == current_user.user_id:
        flash("You cannot review a version you uploaded (no self-approval).")
        return back_to(project_id, asset_id)
    if decision == "CHANGES_REQUESTED" and not feedback:
        flash("Please write feedback explaining what needs to change.")
        return back_to(project_id, asset_id)

    if not transition(version_id, "PENDING_REVIEW", decision):
        db.session.rollback()
        flash("Someone else already reviewed this version, or it was withdrawn.")
        return back_to(project_id, asset_id)
    db.session.add(Review(version_id=version_id, reviewer_id=current_user.user_id,
                          decision=decision, feedback=feedback or None))
    log(project_id, asset_id, "REVIEW_" + decision, version_number=version.version_number)
    db.session.commit()  # status change + review row are saved together
    flash(f"v{version.version_number} {'approved' if decision == 'APPROVED' else 'sent back for changes'}.")
    return back_to(project_id, asset_id)
