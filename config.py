"""Application configuration.

Local development reads values from a .env file. On AWS the same names are
filled from SSM Parameter Store at boot (Section 4.1.4), so no secret is
stored in code, the AMI or user data.
"""
import os

from dotenv import load_dotenv

load_dotenv()

BASE_DIR = os.path.abspath(os.path.dirname(__file__))


class Config:
    SECRET_KEY = os.environ.get("SECRET_KEY", "dev-only-not-secret")
    SQLALCHEMY_DATABASE_URI = os.environ.get("DATABASE_URL") or (
        "sqlite:///" + os.path.join(BASE_DIR, "revora-local.db")
    )
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    # Bounded connection pool (Section 3.3.2): 4 + 1 overflow per worker.
    SQLALCHEMY_ENGINE_OPTIONS = {"pool_pre_ping": True}

    S3_BUCKET = os.environ.get("S3_BUCKET", "")
    # Used only when S3_BUCKET is empty (laptop testing). Git-ignored.
    LOCAL_UPLOAD_DIR = os.path.join(BASE_DIR, "local_uploads")
    AWS_REGION = os.environ.get("AWS_REGION", "us-east-1")
    MAX_CONTENT_LENGTH = int(os.environ.get("MAX_UPLOAD_MB", "20")) * 1024 * 1024
    PRESIGNED_URL_SECONDS = 300

    # Security (Table 18): CSRF tokens on every form; lock a login after
    # repeated failures from the same address for the same email.
    CSRF_ENABLED = True
    LOGIN_MAX_FAILURES = 5
    LOGIN_WINDOW_SECONDS = 600

    # Reconciliation (Section 3.4): UPLOADING rows older than this are checked.
    RECONCILE_AFTER_MINUTES = int(os.environ.get("RECONCILE_AFTER_MINUTES", "15"))
    # Deep-dive testing ONLY: "before_store" or "after_store" makes uploads crash
    # on purpose so reconciliation can be demonstrated. Ignored outside development.
    SIMULATE_CRASH = (os.environ.get("SIMULATE_CRASH", "")
                      if os.environ.get("FLASK_ENV") == "development" else "")

    # Session cookie hardening (Table 18). SESSION_COOKIE_SECURE is relaxed
    # locally because the laptop runs plain HTTP.
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = os.environ.get("FLASK_ENV") != "development"


class ProductionConfig(Config):
    SQLALCHEMY_ENGINE_OPTIONS = {"pool_pre_ping": True, "pool_size": 4, "max_overflow": 1}
