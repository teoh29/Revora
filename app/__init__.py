"""Revora application factory."""
import os

from flask import Flask
from flask_login import LoginManager
from flask_sqlalchemy import SQLAlchemy

db = SQLAlchemy()
login_manager = LoginManager()
login_manager.login_view = "auth.login"


def create_app():
    app = Flask(__name__)
    if os.environ.get("FLASK_ENV") == "development":
        app.config.from_object("config.Config")
    else:
        app.config.from_object("config.ProductionConfig")

    db.init_app(app)
    login_manager.init_app(app)

    from .blueprints.assets import bp as assets_bp
    from .blueprints.auth import bp as auth_bp
    from .blueprints.health import bp as health_bp
    from .blueprints.projects import bp as projects_bp

    app.register_blueprint(health_bp)
    app.register_blueprint(auth_bp)
    app.register_blueprint(projects_bp)
    app.register_blueprint(assets_bp)

    with app.app_context():
        from . import models  # noqa: F401  (registers tables)
        db.create_all()  # local convenience; schema migrations replace this on AWS

    return app
