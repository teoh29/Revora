"""Revora application factory."""
import hmac
import os
import secrets

from dotenv import load_dotenv
from flask import Flask, abort, request, session
from flask_login import LoginManager
from flask_sqlalchemy import SQLAlchemy

db = SQLAlchemy()
login_manager = LoginManager()
login_manager.login_view = "auth.login"


def create_app(test_config=None):
    load_dotenv()  # read .env before deciding which config to use
    app = Flask(__name__)
    if os.environ.get("FLASK_ENV") == "development":
        app.config.from_object("config.Config")
    else:
        app.config.from_object("config.ProductionConfig")
    if test_config:
        # pytest passes a temporary database and upload folder here, so the
        # tests never touch revora-local.db or local_uploads/.
        app.config.update(test_config)

    production = os.environ.get("FLASK_ENV") != "development" and not app.config.get("TESTING")
    if production:
        # Never run on AWS with a guessable key: sessions could be forged.
        if app.config.get("SECRET_KEY") in (None, "", "dev-only-not-secret"):
            raise RuntimeError("SECRET_KEY is missing. On AWS it must come from SSM /revora/SECRET_KEY.")
        # Behind the ALB: trust exactly one proxy for the client IP and https scheme.
        from werkzeug.middleware.proxy_fix import ProxyFix
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)

    register_csrf(app)

    db.init_app(app)
    login_manager.init_app(app)

    from .blueprints.admin import bp as admin_bp
    from .blueprints.assets import bp as assets_bp
    from .blueprints.auth import bp as auth_bp
    from .blueprints.health import bp as health_bp
    from .blueprints.projects import bp as projects_bp
    from .blueprints.reviews import bp as reviews_bp
    from .blueprints.search import bp as search_bp

    app.register_blueprint(health_bp)
    app.register_blueprint(auth_bp)
    app.register_blueprint(projects_bp)
    app.register_blueprint(assets_bp)
    app.register_blueprint(reviews_bp)
    app.register_blueprint(search_bp)
    app.register_blueprint(admin_bp)

    with app.app_context():
        from . import models  # noqa: F401  (registers tables)
        db.create_all()  # local convenience; schema migrations replace this on AWS

    return app


def register_csrf(app):
    """CSRF protection without extra packages.

    Each session gets a random token. Every form includes it as a hidden field
    ({{ csrf_token() }} in the templates) and every POST must send it back.
    A page on another website cannot read the token, so it cannot forge a
    request in the user's name.
    """
    def csrf_token():
        token = session.get("_csrf")
        if not token:
            token = secrets.token_urlsafe(32)
            session["_csrf"] = token
        return token

    app.jinja_env.globals["csrf_token"] = csrf_token

    @app.before_request
    def check_csrf():
        if request.method != "POST" or not app.config.get("CSRF_ENABLED", True):
            return
        sent = request.form.get("csrf_token", "")
        expected = session.get("_csrf", "")
        if not sent or not expected or not hmac.compare_digest(sent, expected):
            abort(400, "Missing or invalid form token. Reload the page and try again.")
