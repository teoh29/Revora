"""/health and /ready endpoints (Section 4.2).

/health is used by the ALB target group: it only confirms the process is
alive, so a brief database problem does not make every instance unhealthy.
/ready also checks the database and S3 and is used for monitoring/tests.
"""
from flask import Blueprint, current_app, jsonify
from sqlalchemy import text

from .. import db

bp = Blueprint("health", __name__)


@bp.get("/health")
def health():
    return jsonify(status="ok"), 200


@bp.get("/ready")
def ready():
    checks = {}
    try:
        db.session.execute(text("SELECT 1"))
        checks["database"] = "ok"
    except Exception as exc:  # report, do not crash
        checks["database"] = f"error: {exc.__class__.__name__}"

    bucket = current_app.config.get("S3_BUCKET")
    if bucket:
        try:
            import boto3

            boto3.client("s3", region_name=current_app.config["AWS_REGION"]).head_bucket(Bucket=bucket)
            checks["s3"] = "ok"
        except Exception as exc:
            checks["s3"] = f"error: {exc.__class__.__name__}"
    else:
        checks["s3"] = "not configured (local)"

    healthy = all(v == "ok" or v.startswith("not configured") for v in checks.values())
    return jsonify(status="ok" if healthy else "degraded", checks=checks), (200 if healthy else 503)
