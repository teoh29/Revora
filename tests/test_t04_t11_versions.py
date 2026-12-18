"""T04 Version recovery and T11 Upload reconciliation (Table 23).

T04: upload v1 and v2, restore v1 -> v3 is a DRAFT with the hash of v1 and
     the history is unchanged.
T11: force failures between the S3 write and the database commit and check
     that reconciliation leaves RDS and S3 consistent:
     * commit failure   -> row reconciled to DRAFT with matching VersionId and SHA-256
     * crash before S3  -> row reconciled to FAILED
     * duplicate retry  -> no duplicate version
     * S3 timeout       -> version stays unavailable
     * out-of-order     -> the latest version remains correct
     * checksum mismatch-> version stays unavailable and the problem is reported
"""
import hashlib
import os

import pytest
from conftest import AssetVersion, asset_named, count, in_app, new_key, png, versions_of

from app.services import reconcile
from app.services.storage import LocalStorage, StorageError


def sha(b):
    return hashlib.sha256(b).hexdigest()


def run_reconcile(app):
    with app.app_context():
        return reconcile.run(older_than_minutes=0)


# ---------- T04 Version recovery ----------

def test_T04_restore_v1_creates_v3_draft_with_v1_hash(team):
    app = team["owner"].app
    c = team["contributor"]
    c.upload_new(team["pid"], "Poster", png("first"))
    a = asset_named(app, "Poster")
    c.upload_version(team["pid"], a.asset_id, png("second"))
    v1, v2 = versions_of(app, a.asset_id)
    before = [(v.version_id, v.version_number, v.sha256, v.status) for v in (v1, v2)]

    c.restore(team["pid"], a.asset_id, v1.version_id)

    v1_after, v2_after, v3 = versions_of(app, a.asset_id)
    assert v3.version_number == 3
    assert v3.status == "DRAFT"
    assert v3.sha256 == v1.sha256 == sha(png("first"))
    assert v3.restored_from == v1.version_id
    assert [(v.version_id, v.version_number, v.sha256, v.status) for v in (v1_after, v2_after)] == before
    assert c.download(team["pid"], a.asset_id, v3.version_id).get_data() == png("first")
    assert asset_named(app, "Poster").latest_version_no == 3


def test_T04_reviewer_cannot_restore(team):
    app = team["owner"].app
    team["owner"].upload_new(team["pid"], "Poster", png("first"))
    a = asset_named(app, "Poster")
    team["owner"].upload_version(team["pid"], a.asset_id, png("second"))
    v1 = versions_of(app, a.asset_id)[0]
    assert team["reviewer"].restore(team["pid"], a.asset_id, v1.version_id).status_code == 404
    assert len(versions_of(app, a.asset_id)) == 2


def test_T04_restore_is_idempotent(team):
    app = team["owner"].app
    c = team["owner"]
    c.upload_new(team["pid"], "Poster", png("first"))
    a = asset_named(app, "Poster")
    c.upload_version(team["pid"], a.asset_id, png("second"))
    v1 = versions_of(app, a.asset_id)[0]
    key = new_key()
    c.restore(team["pid"], a.asset_id, v1.version_id, key=key)
    c.restore(team["pid"], a.asset_id, v1.version_id, key=key)  # double click
    assert len(versions_of(app, a.asset_id)) == 3


# ---------- T11 Upload reconciliation ----------

def test_T11_commit_failure_reconciled_to_draft(team):
    """S3 write succeeded, database commit never happened."""
    app = team["owner"].app
    c = team["contributor"]
    c.upload_new(team["pid"], "Poster", png("v1"))
    a = asset_named(app, "Poster")

    app.config["SIMULATE_CRASH"] = "after_store"
    with pytest.raises(RuntimeError):
        c.upload_version(team["pid"], a.asset_id, png("v2"))
    app.config["SIMULATE_CRASH"] = ""

    stuck = versions_of(app, a.asset_id)[-1]
    assert stuck.status == "UPLOADING" and stuck.s3_version_id is None
    assert c.download(team["pid"], a.asset_id, stuck.version_id).status_code == 404  # not available yet

    result = run_reconcile(app)
    assert len(result["completed"]) == 1 and not result["errors"]

    fixed = versions_of(app, a.asset_id)[-1]
    assert fixed.status == "DRAFT"
    assert fixed.sha256 == sha(png("v2"))
    assert fixed.file_size == len(png("v2"))
    # the VersionId recorded in RDS is the one that really holds the bytes
    assert c.download(team["pid"], a.asset_id, fixed.version_id).get_data() == png("v2")
    assert result["orphans"] == []


def test_T11_crash_before_store_reconciled_to_failed(team):
    app = team["owner"].app
    c = team["contributor"]
    c.upload_new(team["pid"], "Poster", png("v1"))
    a = asset_named(app, "Poster")

    app.config["SIMULATE_CRASH"] = "before_store"
    with pytest.raises(RuntimeError):
        c.upload_version(team["pid"], a.asset_id, png("v2"))
    app.config["SIMULATE_CRASH"] = ""

    result = run_reconcile(app)
    assert len(result["failed"]) == 1
    assert versions_of(app, a.asset_id)[-1].status == "FAILED"


def test_T11_duplicate_retry_creates_one_version(team):
    app = team["owner"].app
    c = team["contributor"]
    key = new_key()
    c.upload_new(team["pid"], "Poster", png("v1"), key=key)
    c.upload_new(team["pid"], "Poster", png("v1"), key=key)  # browser retry / double click
    assert count(app, AssetVersion) == 1
    a = asset_named(app, "Poster")
    key2 = new_key()
    c.upload_version(team["pid"], a.asset_id, png("v2"), key=key2)
    c.upload_version(team["pid"], a.asset_id, png("v2"), key=key2)
    assert len(versions_of(app, a.asset_id)) == 2


def test_T11_s3_timeout_version_stays_unavailable(team, monkeypatch):
    app = team["owner"].app
    c = team["contributor"]
    c.upload_new(team["pid"], "Poster", png("v1"))
    a = asset_named(app, "Poster")

    def timeout(*args, **kwargs):
        raise StorageError("Read timeout on endpoint URL")
    monkeypatch.setattr(LocalStorage, "put", timeout)
    c.upload_version(team["pid"], a.asset_id, png("v2"))
    monkeypatch.undo()

    failed = versions_of(app, a.asset_id)[-1]
    assert failed.status == "FAILED" and failed.s3_version_id is None
    assert c.download(team["pid"], a.asset_id, failed.version_id).status_code == 404
    # The good version is still the one people can use.
    v1 = versions_of(app, a.asset_id)[0]
    assert c.download(team["pid"], a.asset_id, v1.version_id).get_data() == png("v1")


def test_T11_out_of_order_completion_keeps_latest_correct(team):
    """v2 gets stuck, v3 finishes first, then v2 is repaired later."""
    app = team["owner"].app
    c = team["contributor"]
    c.upload_new(team["pid"], "Poster", png("v1"))
    a = asset_named(app, "Poster")

    app.config["SIMULATE_CRASH"] = "after_store"
    with pytest.raises(RuntimeError):
        c.upload_version(team["pid"], a.asset_id, png("v2"))
    app.config["SIMULATE_CRASH"] = ""
    c.upload_version(team["pid"], a.asset_id, png("v3"))

    run_reconcile(app)

    v1, v2, v3 = versions_of(app, a.asset_id)
    assert [v.version_number for v in (v1, v2, v3)] == [1, 2, 3]
    assert v2.status == "DRAFT" and v2.sha256 == sha(png("v2"))
    assert v3.sha256 == sha(png("v3"))
    assert asset_named(app, "Poster").latest_version_no == 3  # v3 is still the latest


def test_T11_checksum_mismatch_stays_unavailable(team):
    app = team["owner"].app
    c = team["contributor"]
    c.upload_new(team["pid"], "Poster", png("v1"))
    a = asset_named(app, "Poster")

    app.config["SIMULATE_CRASH"] = "after_store"
    with pytest.raises(RuntimeError):
        c.upload_version(team["pid"], a.asset_id, png("v2"))
    app.config["SIMULATE_CRASH"] = ""

    # Corrupt the stored bytes so they no longer match the SHA-256 in metadata.
    folder = os.path.join(app.config["LOCAL_UPLOAD_DIR"], *a.s3_object_key.split("/"))
    stuck = versions_of(app, a.asset_id)[-1]
    for name in os.listdir(folder):
        meta = os.path.join(folder, name + ".meta.json")
        if not name.endswith(".meta.json") and os.path.exists(meta) and stuck.upload_id in open(meta).read():
            with open(os.path.join(folder, name), "wb") as f:
                f.write(b"corrupted")

    result = run_reconcile(app)
    assert any("do not match" in e for e in result["errors"])  # the failure is reported
    v2 = versions_of(app, a.asset_id)[-1]
    assert v2.status == "UPLOADING"  # never made available
    assert c.download(team["pid"], a.asset_id, v2.version_id).status_code == 404


def test_T11_recent_uploads_are_left_alone(team):
    """The job must not touch an upload that may still be in progress."""
    app = team["owner"].app
    c = team["contributor"]
    c.upload_new(team["pid"], "Poster", png("v1"))
    a = asset_named(app, "Poster")
    app.config["SIMULATE_CRASH"] = "after_store"
    with pytest.raises(RuntimeError):
        c.upload_version(team["pid"], a.asset_id, png("v2"))
    app.config["SIMULATE_CRASH"] = ""

    with app.app_context():
        result = reconcile.run(older_than_minutes=15)  # the real setting
    assert result["checked"] == 0
    assert versions_of(app, a.asset_id)[-1].status == "UPLOADING"


def test_T11_dry_run_changes_nothing(team):
    app = team["owner"].app
    c = team["contributor"]
    c.upload_new(team["pid"], "Poster", png("v1"))
    a = asset_named(app, "Poster")
    app.config["SIMULATE_CRASH"] = "before_store"
    with pytest.raises(RuntimeError):
        c.upload_version(team["pid"], a.asset_id, png("v2"))
    app.config["SIMULATE_CRASH"] = ""

    with app.app_context():
        result = reconcile.run(older_than_minutes=0, dry_run=True)
    assert len(result["failed"]) == 1
    assert versions_of(app, a.asset_id)[-1].status == "UPLOADING"
