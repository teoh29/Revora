"""Assets, versioned uploads and restore (FR04, FR05, FR07, FR08).

Every upload follows reserve -> store -> confirm (Section 3.4):

1. RESERVE  (DB transaction 1): lock the asset row, take the next version
   number and insert an ASSET_VERSIONS row with status UPLOADING, a fresh
   upload_id and the form's idempotency_key. Committed BEFORE touching S3,
   so a crash after this point leaves a row that reconciliation can find.
2. STORE    (S3): single-part PutObject with a SHA-256 checksum and the
   upload_id in the object metadata. S3 returns the new VersionId.
3. CONFIRM  (DB transaction 2): save s3_version_id, size and sha256 and move
   the version to DRAFT. If STORE failed, the version moves to FAILED.

Restore (FR08) uses the same three steps: it never deletes or overwrites
history. The chosen old version is copied (server-side in S3) into a NEW
version, and restored_from records which version it came from.

The idempotency_key is generated when the form is shown. If the same form
is submitted twice (double click, browser retry) the unique constraint
(uploaded_by, idempotency_key) means only one version is ever created.
"""
import hashlib
import os

from flask import (Blueprint, abort, current_app, flash, redirect, render_template,
                   request, send_file, url_for)
from flask_login import current_user, login_required
from werkzeug.utils import secure_filename

from .. import db
from ..models import ActivityLog, Asset, AssetVersion, Project, Review, User, new_uuid, now
from ..services.storage import StorageError, get_storage
from .projects import require_role

bp = Blueprint("assets", __name__)

UPLOAD_ROLES = ("OWNER", "CONTRIBUTOR")
# FR04: PDF, PNG and JPEG only, up to 20 MB. All three are safe to preview inline.
ALLOWED_TYPES = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "pdf": "application/pdf",
}


# ---------- helpers ----------

def log(project_id, action, asset_id=None, **details):
    db.session.add(ActivityLog(user_id=current_user.user_id, project_id=project_id,
                               asset_id=asset_id, action=action, details=details or None))


def get_asset(project_id, asset_id):
    asset = Asset.query.filter_by(asset_id=asset_id, project_id=project_id, archived_at=None).first()
    if asset is None:
        abort(404)
    return asset


def read_upload():
    """Validate the uploaded file. Returns (data, extension) or (None, error message)."""
    f = request.files.get("file")
    if f is None or not f.filename:
        return None, "Choose a file to upload."
    filename = secure_filename(f.filename)
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext not in ALLOWED_TYPES:
        return None, "File type not allowed. Use: " + ", ".join(sorted(ALLOWED_TYPES)) + "."
    data = f.read()  # at most MAX_UPLOAD_MB, enforced by Flask before this point
    if not data:
        return None, "The file is empty."
    return data, ext


def find_existing_attempt(idempotency_key):
    return AssetVersion.query.filter_by(uploaded_by=current_user.user_id,
                                        idempotency_key=idempotency_key).first()


def explain_existing(version):
    if version.status == "FAILED":
        flash("That upload already failed. Please choose the file and try again.")
    elif version.status == "UPLOADING":
        flash("That upload is still being processed.")
    else:
        flash("That file was already uploaded (duplicate submission ignored).")


def reserve_version(asset, idempotency_key, restored_from=None):
    """Step 1: next version number + UPLOADING row, committed before S3."""
    locked = db.session.query(Asset).filter_by(asset_id=asset.asset_id).with_for_update().one()
    locked.latest_version_no += 1  # row lock (MySQL) stops two uploads taking the same number
    version = AssetVersion(
        asset_id=asset.asset_id,
        version_number=locked.latest_version_no,
        status="UPLOADING",
        upload_id=new_uuid(),
        idempotency_key=idempotency_key,
        uploaded_by=current_user.user_id,
        restored_from=restored_from,
    )
    db.session.add(version)
    db.session.commit()
    return version


def finish(version_id, values):
    """Conditional confirm: only moves a version that is still UPLOADING, so the
    request and the reconciliation job can never both finish the same upload."""
    return (AssetVersion.query.filter_by(version_id=version_id, status="UPLOADING")
            .update(values, synchronize_session=False)) == 1


def store_and_confirm(project_id, asset, version, data, ext):
    """Steps 2 and 3. Returns True if the version reached DRAFT."""
    sha256_hex = hashlib.sha256(data).hexdigest()
    crash = current_app.config.get("SIMULATE_CRASH")  # laptop testing only, see config.py
    if crash == "before_store":
        raise RuntimeError("Simulated crash after RESERVE, before STORE")
    try:
        s3_version_id = get_storage().put(
            key=asset.s3_object_key,
            data=data,
            sha256_hex=sha256_hex,
            content_type=ALLOWED_TYPES[ext],
            metadata={"upload-id": version.upload_id, "sha256": sha256_hex},
        )
    except StorageError as exc:
        current_app.logger.warning("upload %s failed: %s", version.upload_id, exc)
        if finish(version.version_id, {"status": "FAILED", "updated_at": now()}):
            log(project_id, "UPLOAD_FAILED", asset.asset_id, version_number=version.version_number)
        db.session.commit()
        return False
    if crash == "after_store":
        raise RuntimeError("Simulated crash after STORE, before CONFIRM")

    if finish(version.version_id, {"s3_version_id": s3_version_id, "file_size": len(data),
                                   "sha256": sha256_hex, "status": "DRAFT", "updated_at": now()}):
        log(project_id, "VERSION_UPLOADED", asset.asset_id,
            version_number=version.version_number, size=len(data))
    db.session.commit()
    db.session.refresh(version)
    return version.status == "DRAFT"


# ---------- routes ----------

@bp.post("/projects/<project_id>/assets")
@login_required
def create_asset(project_id):
    """Create a new asset and upload its version 1."""
    require_role(project_id, *UPLOAD_ROLES)
    back = redirect(url_for("projects.view_project", project_id=project_id))
    key = request.form.get("idempotency_key", "")
    if len(key) != 36:
        abort(400)

    existing = find_existing_attempt(key)
    if existing:
        explain_existing(existing)
        return back

    name = request.form.get("asset_name", "").strip()
    if not name:
        flash("Asset name is required.")
        return back
    data, ext = read_upload()
    if data is None:
        flash(ext)
        return back

    asset_id = new_uuid()
    asset = Asset(asset_id=asset_id, project_id=project_id, asset_name=name[:255], file_type=ext,
                  s3_object_key=f"projects/{project_id}/assets/{asset_id}",
                  created_by=current_user.user_id)
    db.session.add(asset)
    log(project_id, "ASSET_CREATED", asset_id, asset_name=name)
    db.session.flush()

    version = reserve_version(asset, key)  # commits asset + UPLOADING version together
    if store_and_confirm(project_id, asset, version, data, ext):
        flash(f"Uploaded {name} (version 1).")
        return redirect(url_for("assets.view_asset", project_id=project_id, asset_id=asset_id))
    flash("Upload failed. The file was not saved. Please try again.")
    return back


@bp.post("/projects/<project_id>/assets/<asset_id>/versions")
@login_required
def upload_version(project_id, asset_id):
    """Upload a new version of an existing asset."""
    require_role(project_id, *UPLOAD_ROLES)
    asset = get_asset(project_id, asset_id)
    back = redirect(url_for("assets.view_asset", project_id=project_id, asset_id=asset_id))
    key = request.form.get("idempotency_key", "")
    if len(key) != 36:
        abort(400)

    existing = find_existing_attempt(key)
    if existing:
        explain_existing(existing)
        return back

    data, ext = read_upload()
    if data is None:
        flash(ext)
        return back
    if ext != asset.file_type:
        flash(f"A new version must be the same file type as the asset (.{asset.file_type}).")
        return back

    version = reserve_version(asset, key)
    if store_and_confirm(project_id, asset, version, data, ext):
        flash(f"Uploaded version {version.version_number}.")
    else:
        flash("Upload failed. The file was not saved. Please try again.")
    return back


@bp.post("/projects/<project_id>/assets/<asset_id>/versions/<version_id>/restore")
@login_required
def restore_version(project_id, asset_id, version_id):
    """Restore an old version by copying it into a new latest version (FR08)."""
    require_role(project_id, *UPLOAD_ROLES)
    asset = get_asset(project_id, asset_id)
    back = redirect(url_for("assets.view_asset", project_id=project_id, asset_id=asset_id))
    key = request.form.get("idempotency_key", "")
    if len(key) != 36:
        abort(400)

    existing = find_existing_attempt(key)
    if existing:
        explain_existing(existing)
        return back

    source = AssetVersion.query.filter_by(version_id=version_id, asset_id=asset_id).first()
    if source is None or not source.s3_version_id or source.status in ("UPLOADING", "FAILED"):
        abort(404)
    if source.version_number == asset.latest_version_no:
        flash("That is already the latest version.")
        return back

    version = reserve_version(asset, key, restored_from=source.version_id)
    try:
        s3_version_id = get_storage().copy_version(
            key=asset.s3_object_key,
            source_version_id=source.s3_version_id,
            content_type=ALLOWED_TYPES.get(asset.file_type),
            metadata={"upload-id": version.upload_id, "sha256": source.sha256 or ""},
        )
    except StorageError as exc:
        current_app.logger.warning("restore %s failed: %s", version.upload_id, exc)
        version.status = "FAILED"
        log(project_id, "RESTORE_FAILED", asset_id, version_number=version.version_number,
            restored_from_version=source.version_number)
        db.session.commit()
        flash("Restore failed. Nothing was changed. Please try again.")
        return back

    version.s3_version_id = s3_version_id
    version.file_size = source.file_size
    version.sha256 = source.sha256  # identical bytes, so the same fingerprint
    version.status = "DRAFT"
    log(project_id, "VERSION_RESTORED", asset_id, version_number=version.version_number,
        restored_from_version=source.version_number)
    db.session.commit()
    flash(f"Restored v{source.version_number} as new version v{version.version_number}.")
    return back


@bp.get("/projects/<project_id>/assets/<asset_id>")
@login_required
def view_asset(project_id, asset_id):
    membership = require_role(project_id)
    project = db.session.get(Project, project_id)
    asset = get_asset(project_id, asset_id)
    versions = (AssetVersion.query.filter_by(asset_id=asset_id)
                .order_by(AssetVersion.version_number.desc()).all())
    reviews = (db.session.query(Review, User, AssetVersion.version_number)
               .join(User, User.user_id == Review.reviewer_id)
               .join(AssetVersion, AssetVersion.version_id == Review.version_id)
               .filter(AssetVersion.asset_id == asset_id)
               .order_by(Review.reviewed_at.desc()).all())
    uploader_ids = {v.uploaded_by for v in versions}
    names = {u.user_id: u.name for u in User.query.filter(User.user_id.in_(uploader_ids)).all()} if uploader_ids else {}
    role = membership.project_role
    return render_template("asset.html", project=project, asset=asset, versions=versions,
                           role=role, can_upload=role in UPLOAD_ROLES,
                           can_review=role in ("OWNER", "REVIEWER"),
                           reviews=reviews, names=names, new_key=new_uuid())


def serve_version(project_id, asset_id, version_id, inline):
    require_role(project_id)  # every member may view, download and preview (Table 7)
    asset = get_asset(project_id, asset_id)
    version = AssetVersion.query.filter_by(version_id=version_id, asset_id=asset_id).first()
    if version is None or not version.s3_version_id or version.status in ("UPLOADING", "FAILED"):
        abort(404)
    mimetype = ALLOWED_TYPES.get(asset.file_type)
    if inline and mimetype is None:
        abort(404)  # only the safe FR04 types are ever shown inside the browser

    filename = secure_filename(f"{asset.asset_name}_v{version.version_number}.{asset.file_type}") \
        or f"asset_v{version.version_number}.{asset.file_type}"
    log(project_id, "VERSION_PREVIEWED" if inline else "VERSION_DOWNLOADED", asset_id,
        version_number=version.version_number)
    db.session.commit()

    storage = get_storage()
    if storage.is_local:
        path = storage.file_path(asset.s3_object_key, version.s3_version_id)
        if not os.path.exists(path):
            abort(404)
        return send_file(path, as_attachment=not inline, download_name=filename, mimetype=mimetype)
    url = storage.download_url(asset.s3_object_key, version.s3_version_id, filename,
                               current_app.config["PRESIGNED_URL_SECONDS"],
                               inline=inline, content_type=mimetype)
    return redirect(url)  # time-limited presigned link (FR06), 300 seconds


@bp.get("/projects/<project_id>/assets/<asset_id>/versions/<version_id>/download")
@login_required
def download_version(project_id, asset_id, version_id):
    return serve_version(project_id, asset_id, version_id, inline=False)


@bp.get("/projects/<project_id>/assets/<asset_id>/versions/<version_id>/preview")
@login_required
def preview_version(project_id, asset_id, version_id):
    return serve_version(project_id, asset_id, version_id, inline=True)


@bp.post("/projects/<project_id>/assets/<asset_id>/archive")
@login_required
def archive_asset(project_id, asset_id):
    """Owner only (Table 7). Archived assets are hidden, not deleted (FR04)."""
    require_role(project_id, "OWNER")
    asset = get_asset(project_id, asset_id)
    asset.archived_at = now()
    log(project_id, "ASSET_ARCHIVED", asset_id, asset_name=asset.asset_name)
    db.session.commit()
    flash(f"{asset.asset_name} was archived. Its versions are kept but hidden.")
    return redirect(url_for("projects.view_project", project_id=project_id))


@bp.app_errorhandler(413)
def too_large(_err):
    flash(f"File is too large. The limit is {current_app.config['MAX_CONTENT_LENGTH'] // (1024 * 1024)} MB.")
    return redirect(request.referrer or url_for("projects.dashboard"))
