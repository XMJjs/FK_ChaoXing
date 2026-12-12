import json
import os
import secrets
from pathlib import Path

from cryptography.fernet import Fernet
from flask import Flask, g, render_template, request, session
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import generate_password_hash

from api.timeutil import format_beijing

from .db import audit, close_db, execute, init_db, query_one, utcnow


def _from_json(value):
    try:
        parsed = json.loads(value or "{}")
        return parsed if isinstance(parsed, dict) else {}
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}


def create_app(test_config=None):
    project_root = Path(__file__).resolve().parent.parent
    data_dir = Path(os.environ.get("CHAOXING_DATA_DIR", project_root / "var")).resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    app = Flask(__name__, instance_relative_config=False)
    app.jinja_env.filters["from_json"] = _from_json
    app.jinja_env.filters["beijing_time"] = format_beijing
    app.config.from_mapping(
        SECRET_KEY=os.environ.get("CHAOXING_SECRET_KEY") or secrets.token_hex(32),
        DATA_ENCRYPTION_KEY=os.environ.get("CHAOXING_ENCRYPTION_KEY") or Fernet.generate_key().decode(),
        DATABASE=str(data_dir / "chaoxing_web.db"),
        USER_DATA_DIR=str(data_dir / "users"),
        PROJECT_ROOT=str(project_root),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.environ.get("CHAOXING_COOKIE_SECURE", "0") == "1",
        PERMANENT_SESSION_LIFETIME=28800,
        MAX_CONTENT_LENGTH=1024 * 1024,
        MANAGED_UPDATES=os.environ.get("CHAOXING_MANAGED_UPDATES") == "1",
    )
    if test_config:
        app.config.update(test_config)
    Path(app.config["USER_DATA_DIR"]).mkdir(parents=True, exist_ok=True)
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    from .update_state import maintenance

    @app.before_request
    def pause_writes_for_update():
        if maintenance() and request.endpoint not in {"healthz", "dashboard.update_status", "static"}:
            return {"error": "软件正在更新，请稍候。"}, 503

    from .auth import auth_bp
    from .dashboard import dashboard_bp
    from .admin import admin_bp
    from .task_queue import queue_bp
    from .homework import ensure_schema, homework_bp
    from .ulearning import ensure_schema as ensure_ulearning_schema, ulearning_bp
    app.register_blueprint(auth_bp)
    app.register_blueprint(dashboard_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(queue_bp)
    app.register_blueprint(homework_bp)
    app.register_blueprint(ulearning_bp)
    app.teardown_appcontext(close_db)

    @app.context_processor
    def inject_globals():
        current_user = g.get("user")
        return {"csrf_token": session.get("csrf_token", ""), "current_user": current_user}

    @app.get("/healthz")
    def healthz():
        try:
            from api.project_info import BUILD_NUMBER, VERSION

            query_one("SELECT 1")
            return {"status": "ok", "service": "chaoxing-webui", "tag": "v" + VERSION, "build": BUILD_NUMBER}
        except Exception:
            return {"status": "error", "service": "chaoxing-webui"}, 503

    @app.after_request
    def security_headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        response.headers["Content-Security-Policy"] = "default-src 'self'; style-src 'self'; script-src 'self'; img-src 'self' data:"
        if request.path.startswith("/api/") or g.get("user"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.errorhandler(400)
    @app.errorhandler(403)
    @app.errorhandler(404)
    @app.errorhandler(500)
    def error_page(error):
        return render_template("error.html", code=error.code, message=error.description), error.code

    with app.app_context():
        init_db()
        ensure_schema()
        ensure_ulearning_schema()
        _bootstrap_admin(app)
    from .scheduler import start_scheduler
    app.extensions["chaoxing_scheduler_thread"] = start_scheduler(app)
    return app


def _bootstrap_admin(app):
    if query_one("SELECT id FROM users WHERE role='admin' LIMIT 1"):
        return
    username = os.environ.get("CHAOXING_ADMIN_USER", "admin")
    password = os.environ.get("CHAOXING_ADMIN_PASSWORD")
    if not password:
        if app.config.get("TESTING"):
            return
        app.logger.warning("No administrator created: set CHAOXING_ADMIN_PASSWORD before deployment")
        return
    cursor = execute("INSERT INTO users(username,password_hash,role,created_at) VALUES(?,?,?,?)",
                     (username, generate_password_hash(password), "admin", utcnow()))
    audit("bootstrap_admin", "user", cursor.lastrowid, {"username": username})
