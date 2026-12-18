"""Revora application factory."""
import os

from dotenv import load_dotenv
from flask import Flask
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
