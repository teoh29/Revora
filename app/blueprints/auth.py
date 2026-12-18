"""Registration, login and logout (FR01), with a login rate limit."""
import threading
import time
from collections import deque

from flask import Blueprint, current_app, flash, redirect, render_template, request, url_for
from flask_login import login_required, login_user, logout_user

from .. import db
from ..models import User

bp = Blueprint("auth", __name__, url_prefix="/auth")


@bp.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        if not name or not email or len(password) < 8:
            flash("Name, email and a password of at least 8 characters are required.")
            return render_template("register.html"), 400
        if User.query.filter_by(email=email).first():
            flash("An account with this email already exists.")
            return render_template("register.html"), 409
        user = User(name=name, email=email)
        user.set_password(password)
        db.session.add(user)
        db.session.commit()
        flash("Account created. Please log in.")
        return redirect(url_for("auth.login"))
    return render_template("register.html")


# ---------- login rate limit ----------
# Failed attempts are counted per (client IP, email) inside a time window.
# Kept in memory per server process: simple, and enough to stop password
# guessing. (Each EC2 instance counts separately behind the load balancer.)
_lock = threading.Lock()


def _failures():
    return current_app.extensions.setdefault("revora_login_failures", {})


def _key(email):
    return f"{request.remote_addr}|{email}"


def _recent(key):
    window = current_app.config["LOGIN_WINDOW_SECONDS"]
    attempts = _failures().get(key, deque())
    while attempts and attempts[0] < time.time() - window:
        attempts.popleft()
    return attempts


def _is_locked(key):
    with _lock:
        return len(_recent(key)) >= current_app.config["LOGIN_MAX_FAILURES"]


def _record_failure(key):
    with _lock:
        _failures().setdefault(key, deque()).append(time.time())


def _clear(key):
    with _lock:
        _failures().pop(key, None)


@bp.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        key = _key(email)
        if _is_locked(key):
            minutes = current_app.config["LOGIN_WINDOW_SECONDS"] // 60
            flash(f"Too many failed attempts. Please wait {minutes} minutes and try again.")
            return render_template("login.html"), 429
        user = User.query.filter_by(email=email).first()
        if user and user.is_active and user.check_password(request.form.get("password", "")):
            _clear(key)
            login_user(user)
            return redirect(url_for("projects.dashboard"))
        _record_failure(key)
        flash("Invalid email or password.")  # same message for both cases
        return render_template("login.html"), 401
    return render_template("login.html")


@bp.post("/logout")
@login_required
def logout():
    logout_user()
    return redirect(url_for("auth.login"))
