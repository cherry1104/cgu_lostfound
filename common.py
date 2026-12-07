import os
import time
from pathlib import Path

from dotenv import load_dotenv
from flask import Flask, flash, redirect, request
from flask_wtf.csrf import CSRFProtect
from sqlalchemy.engine import URL
from werkzeug.middleware.proxy_fix import ProxyFix

from models import db, upgrade_schema


BASE = Path(__file__).resolve().parent
load_dotenv(BASE / ".env", interpolate=False)

UPLOAD_DIR = Path(
    os.environ.get("UPLOAD_DIR", str(BASE / "uploads"))
).resolve()

csrf = CSRFProtect()


def create_app(template_folder, cookie_name):
    secret = os.environ.get("SECRET_KEY")

    if not secret:
        raise RuntimeError("請先設定 SECRET_KEY 環境變數")

    if os.environ.get("DB_HOST"):
        uri = URL.create(
            drivername="postgresql+psycopg",
            username=os.environ["DB_USER"],
            password=os.environ["DB_PASSWORD"],
            host=os.environ["DB_HOST"],
            port=int(os.environ.get("DB_PORT", "5432")),
            database=os.environ.get("DB_NAME", "postgres"),
            query={"sslmode": "require"},
        )
    else:
        uri = os.environ.get(
            "DATABASE_URL",
            "sqlite:///" + str(BASE / "lostfound.db"),
        )

        if uri.startswith("postgres://"):
            uri = "postgresql+psycopg://" + uri[len("postgres://"):]
        elif uri.startswith("postgresql://"):
            uri = "postgresql+psycopg://" + uri[len("postgresql://"):]

    app = Flask(__name__, template_folder=template_folder)

    app.config.update(
        SECRET_KEY=secret,
        SQLALCHEMY_DATABASE_URI=uri,
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        MAX_CONTENT_LENGTH=5 * 1024 * 1024,
        SESSION_COOKIE_NAME=cookie_name,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.environ.get("COOKIE_SECURE", "0") == "1",
        SQLALCHEMY_ENGINE_OPTIONS={"pool_pre_ping": True},
    )

    # Render 等平台在前面有一層代理：讀取 X-Forwarded-For，才能辨識每位使用者的真實 IP
    #（否則所有人共用同一個送出次數限制）
    if os.environ.get("TRUST_PROXY", "1") == "1":
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)

    @app.errorhandler(413)
    def too_large(_error):
        flash("檔案太大：照片請小於 5MB。", "danger")
        return redirect(request.referrer or "/")

    @app.errorhandler(429)
    def too_many(_error):
        flash("操作太頻繁，請稍後再試。", "warning")
        return redirect(request.referrer or "/")

    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

    db.init_app(app)
    csrf.init_app(app)

    with app.app_context():
        # 前台、後台同時啟動時可能同時建立資料表；失敗就稍等再試一次
        for attempt in range(3):
            try:
                db.create_all()
                break
            except Exception:
                if attempt == 2:
                    raise
                time.sleep(2)
        upgrade_schema()  # 舊資料庫自動補欄位、移除舊的認領唯一索引

    return app