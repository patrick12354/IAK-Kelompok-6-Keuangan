"""Server Keuangan (FP UAS IAK 2026, Kelompok UAS 6, studi kasus Spotify)."""
import json
import os
from pathlib import Path

from flask import Flask, jsonify, redirect, render_template, request, url_for

from . import db as dbmod

ROOT = Path(__file__).resolve().parent.parent


def _bersih(d):
    """Buang kunci komentar '_catatan' dari config."""
    if isinstance(d, dict):
        return {k: _bersih(v) for k, v in d.items() if not k.startswith("_")}
    return d


def muat_config(path=None):
    path = Path(path or os.environ.get("KEUANGAN_CONFIG") or ROOT / "config.json")
    if not path.exists():
        path = ROOT / "config.contoh.json"
        print("PERINGATAN: config.json belum ada, memakai config.contoh.json (secret contoh, hanya untuk lokal).")
    return _bersih(json.loads(path.read_text(encoding="utf-8"))), path


def create_app(overrides=None):
    app = Flask(__name__, instance_path=str(ROOT / "instance"))
    cfg, path = muat_config((overrides or {}).get("CONFIG_PATH"))
    app.config.update(
        DATABASE=os.environ.get("KEUANGAN_DB") or str(Path(app.instance_path) / "keuangan.db"),
        PERIODE_DEMO=cfg.get("periode_demo", "2026-12"),
        CLIENT_ID_SENDIRI=cfg.get("client_id_sendiri", "keuangan"),
        KLIEN_MASUK=cfg.get("klien_masuk", {}),
        MITRA=cfg.get("mitra", {}),
        CONFIG_FILE=str(path),
        LOGIN=cfg.get("login") or None,
        JSON_SORT_KEYS=False,
    )
    if overrides:
        app.config.update(overrides)
    from datetime import timedelta
    from .auth import secret_key
    app.secret_key = os.environ.get("KEUANGAN_SECRET_KEY") or secret_key(app.instance_path)
    app.config.setdefault("PERMANENT_SESSION_LIFETIME", timedelta(days=7))
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.json.sort_keys = False
    app.json.ensure_ascii = False

    Path(app.config["DATABASE"]).parent.mkdir(parents=True, exist_ok=True)
    conn = dbmod.connect(app.config["DATABASE"])
    try:
        dbmod.init_db(conn, app.config["KLIEN_MASUK"])
    finally:
        conn.close()
    app.teardown_appcontext(dbmod.close_db)

    from . import api, auth, pdf, ui
    app.register_blueprint(auth.bp)
    app.register_blueprint(pdf.bp)
    app.register_blueprint(api.bp)
    app.register_blueprint(ui.bp)

    def _api_path():
        return request.path.startswith(("/v1", "/oauth", "/ui/api"))

    @app.errorhandler(404)
    def _404(_e):
        if _api_path():
            return jsonify({"error": f"endpoint {request.method} {request.path} tidak ada"}), 404
        return render_template("error.html", kode=404, pesan="Halaman tidak ditemukan."), 404

    @app.errorhandler(405)
    def _405(_e):
        return jsonify({"error": f"metode {request.method} tidak didukung untuk {request.path}"}), 405

    @app.errorhandler(500)
    def _500(_e):
        if _api_path():
            return jsonify({"error": "terjadi kesalahan di server Keuangan"}), 500
        return render_template("error.html", kode=500, pesan="Terjadi kesalahan di server."), 500

    @app.get("/")
    def index():
        return redirect(url_for("ui.ringkasan"))

    return app
