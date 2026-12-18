"""Reconciliation job (Section 3.4): repairs uploads left in UPLOADING.

Why it is needed
----------------
An upload touches two systems that cannot share one transaction: RDS (the
ASSET_VERSIONS row) and S3 (the file). If the instance dies between RESERVE
and CONFIRM, the row is stuck in UPLOADING. Two cases are possible:

  A. Crash before STORE  -> no S3 object carries this upload_id.
                            Nothing to keep, so the row becomes FAILED.
  B. Crash after STORE   -> an S3 version DOES carry this upload_id in its
                            metadata. The file is safe, so the row is completed
                            (s3_version_id, size, sha256) and becomes DRAFT.

How it works
------------
1. GET_LOCK (MySQL) so only ONE instance in the Auto Scaling group runs it.
2. Find UPLOADING rows older than RECONCILE_AFTER_MINUTES (so an upload that
   is still in progress is never touched).
3. For each, ListObjectVersions + HeadObject on the asset's key and look for
   metadata upload-id == the row's upload_id.
4. Finish the row with the same conditional UPDATE ... WHERE status='UPLOADING'
   used by the upload request, so the two can never both finish it.
5. Report S3 versions whose upload-id matches no completed row ("orphans").
   They are only reported, never deleted: S3 versioning keeps them safe and a
   person decides.
"""
from datetime import timedelta

from flask import current_app
from sqlalchemy import text

from .. import db
from ..models import ActivityLog, Asset, AssetVersion, now
from .storage import StorageError, get_storage

LOCK_NAME = "revora_reconcile"


class _Lock:
    """MySQL named lock held on its own connection for the whole run.
    SQLite (laptop) has no GET_LOCK, and only one process runs there anyway."""

    def __enter__(self):
        self.conn = None
        if db.engine.dialect.name != "mysql":
            return True
        self.conn = db.engine.connect()
        got = self.conn.execute(text("SELECT GET_LOCK(:n, 0)"), {"n": LOCK_NAME}).scalar()
        return got == 1

    def __exit__(self, *exc):
        if self.conn is not None:
            self.conn.execute(text("SELECT RELEASE_LOCK(:n)"), {"n": LOCK_NAME})
            self.conn.close()


def _finish(version_id, values):
    return (AssetVersion.query.filter_by(version_id=version_id, status="UPLOADING")
            .update(values, synchronize_session=False)) == 1


def _log(asset, action, **details):
    # System action: recorded against the user who started the upload.
    db.session.add(ActivityLog(user_id=details.pop("user_id"), project_id=asset.project_id,
                               asset_id=asset.asset_id, action=action, details=details))


def run(older_than_minutes=None, dry_run=False):
    """Returns a summary dict. With dry_run=True nothing is changed."""
    if older_than_minutes is None:
        older_than_minutes = current_app.config["RECONCILE_AFTER_MINUTES"]
    summary = {"locked": False, "checked": 0, "completed": [], "failed": [], "orphans": [], "errors": []}

    with _Lock() as got_lock:
        if not got_lock:
            summary["errors"].append("Another instance is already reconciling; skipped.")
            return summary
        summary["locked"] = True

        cutoff = now() - timedelta(minutes=older_than_minutes)
        stuck = (db.session.query(AssetVersion, Asset)
                 .join(Asset, Asset.asset_id == AssetVersion.asset_id)
                 .filter(AssetVersion.status == "UPLOADING", AssetVersion.created_at <= cutoff.replace(tzinfo=None))
                 .order_by(AssetVersion.created_at).all())
        summary["checked"] = len(stuck)
        storage = get_storage()

        for version, asset in stuck:
            label = f"{asset.asset_name} v{version.version_number}"
            try:
                found = [o for o in storage.list_versions(asset.s3_object_key)
                         if o["metadata"].get("upload-id") == version.upload_id]
            except StorageError as exc:
                summary["errors"].append(f"{label}: could not list storage ({exc})")
                continue

            if found:
                obj = found[0]
                expected = obj["metadata"].get("sha256")
                if expected and obj["stored_sha256"] and expected != obj["stored_sha256"]:
                    summary["errors"].append(f"{label}: stored bytes do not match their SHA-256; left for manual check")
                    continue
                summary["completed"].append(label)
                if not dry_run and _finish(version.version_id, {
                        "s3_version_id": obj["version_id"], "file_size": obj["size"],
                        "sha256": expected or obj["stored_sha256"], "status": "DRAFT", "updated_at": now()}):
                    _log(asset, "RECONCILED_COMPLETED", user_id=version.uploaded_by,
                         version_number=version.version_number)
            else:
                summary["failed"].append(label)
                if not dry_run and _finish(version.version_id, {"status": "FAILED", "updated_at": now()}):
                    _log(asset, "RECONCILED_FAILED", user_id=version.uploaded_by,
                         version_number=version.version_number)
            if not dry_run:
                db.session.commit()

        # Orphan report: stored versions whose row is missing or FAILED.
        # (Rows still UPLOADING are in progress, so their files are not orphans.)
        known = {v.upload_id for v in AssetVersion.query.filter(AssetVersion.status != "FAILED").all()}
        for asset in Asset.query.all():
            try:
                for obj in storage.list_versions(asset.s3_object_key):
                    uid = obj["metadata"].get("upload-id")
                    if uid and uid not in known:
                        summary["orphans"].append(f"{asset.asset_name}: storage version {obj['version_id'][:12]}")
            except StorageError as exc:
                summary["errors"].append(f"{asset.asset_name}: could not list storage ({exc})")

    return summary
