"""SQLAlchemy models matching the ERD (Figure 5, Table 14).

Core entities use UUID keys stored as CHAR(36); ACTIVITY_LOGS uses BIGINT.
"""
import uuid
from datetime import datetime, timezone

from flask_login import UserMixin
from werkzeug.security import check_password_hash, generate_password_hash

from . import db, login_manager


def new_uuid():
    return str(uuid.uuid4())


def now():
    return datetime.now(timezone.utc)


class User(UserMixin, db.Model):
    __tablename__ = "users"
    user_id = db.Column(db.String(36), primary_key=True, default=new_uuid)
    name = db.Column(db.String(100), nullable=False)
    email = db.Column(db.String(255), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    account_role = db.Column(db.Enum("USER", "SYSTEM_ADMIN", name="account_role"), default="USER", nullable=False)
    is_active_flag = db.Column("is_active", db.Boolean, default=True, nullable=False)
    created_at = db.Column(db.DateTime, default=now, nullable=False)

    def get_id(self):
        return self.user_id

    @property
    def is_active(self):
        return self.is_active_flag

    def set_password(self, raw):
        self.password_hash = generate_password_hash(raw)

    def check_password(self, raw):
        return check_password_hash(self.password_hash, raw)


@login_manager.user_loader
def load_user(user_id):
    # A deactivated account is logged out on its next request, not only at next login.
    user = db.session.get(User, user_id)
    return user if user is not None and user.is_active else None


class Project(db.Model):
    __tablename__ = "projects"
    project_id = db.Column(db.String(36), primary_key=True, default=new_uuid)
    project_name = db.Column(db.String(150), nullable=False)
    description = db.Column(db.Text)
    owner_id = db.Column(db.String(36), db.ForeignKey("users.user_id"), nullable=False)
    archived_at = db.Column(db.DateTime)
    created_at = db.Column(db.DateTime, default=now, nullable=False)


class ProjectMember(db.Model):
    __tablename__ = "project_members"
    __table_args__ = (db.UniqueConstraint("project_id", "user_id"),)
    membership_id = db.Column(db.String(36), primary_key=True, default=new_uuid)
    project_id = db.Column(db.String(36), db.ForeignKey("projects.project_id"), nullable=False)
    user_id = db.Column(db.String(36), db.ForeignKey("users.user_id"), nullable=False)
    project_role = db.Column(db.Enum("OWNER", "CONTRIBUTOR", "REVIEWER", name="project_role"), nullable=False)
    added_at = db.Column(db.DateTime, default=now, nullable=False)


class Asset(db.Model):
    __tablename__ = "assets"
    asset_id = db.Column(db.String(36), primary_key=True, default=new_uuid)
    project_id = db.Column(db.String(36), db.ForeignKey("projects.project_id"), nullable=False)
    asset_name = db.Column(db.String(255), nullable=False)
    file_type = db.Column(db.String(50), nullable=False)
    s3_object_key = db.Column(db.String(512), unique=True, nullable=False)
    created_by = db.Column(db.String(36), db.ForeignKey("users.user_id"), nullable=False)
    latest_version_no = db.Column(db.Integer, default=0, nullable=False)
    archived_at = db.Column(db.DateTime)
    created_at = db.Column(db.DateTime, default=now, nullable=False)


VERSION_STATES = ("UPLOADING", "DRAFT", "PENDING_REVIEW", "APPROVED", "CHANGES_REQUESTED", "FAILED")


class AssetVersion(db.Model):
    __tablename__ = "asset_versions"
    __table_args__ = (
        db.UniqueConstraint("asset_id", "version_number"),
        db.UniqueConstraint("uploaded_by", "idempotency_key"),
    )
    version_id = db.Column(db.String(36), primary_key=True, default=new_uuid)
    asset_id = db.Column(db.String(36), db.ForeignKey("assets.asset_id"), nullable=False)
    version_number = db.Column(db.Integer, nullable=False)
    s3_version_id = db.Column(db.String(255))
    file_size = db.Column(db.BigInteger)
    sha256 = db.Column(db.String(64))
    status = db.Column(db.Enum(*VERSION_STATES, name="version_status"), default="UPLOADING", nullable=False)
    upload_id = db.Column(db.String(36), unique=True, nullable=False, default=new_uuid)
    idempotency_key = db.Column(db.String(36), nullable=False)
    uploaded_by = db.Column(db.String(36), db.ForeignKey("users.user_id"), nullable=False)
    restored_from = db.Column(db.String(36), db.ForeignKey("asset_versions.version_id"))
    created_at = db.Column(db.DateTime, default=now, nullable=False)
    updated_at = db.Column(db.DateTime, default=now, onupdate=now, nullable=False)


class Review(db.Model):
    __tablename__ = "reviews"
    review_id = db.Column(db.String(36), primary_key=True, default=new_uuid)
    version_id = db.Column(db.String(36), db.ForeignKey("asset_versions.version_id"), nullable=False)
    reviewer_id = db.Column(db.String(36), db.ForeignKey("users.user_id"), nullable=False)
    decision = db.Column(db.Enum("APPROVED", "CHANGES_REQUESTED", name="review_decision"), nullable=False)
    feedback = db.Column(db.Text)
    reviewed_at = db.Column(db.DateTime, default=now, nullable=False)


class ActivityLog(db.Model):
    __tablename__ = "activity_logs"
    log_id = db.Column(db.BigInteger().with_variant(db.Integer, "sqlite"), primary_key=True, autoincrement=True)
    user_id = db.Column(db.String(36), db.ForeignKey("users.user_id"), nullable=False)
    project_id = db.Column(db.String(36), db.ForeignKey("projects.project_id"))
    asset_id = db.Column(db.String(36), db.ForeignKey("assets.asset_id"))
    action = db.Column(db.String(100), nullable=False)
    details = db.Column(db.JSON)
    created_at = db.Column(db.DateTime, default=now, nullable=False)
