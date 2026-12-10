"""Login staf keuangan untuk tampilan web (/ui/...).

API untuk kelompok lain (/v1, /oauth) tidak ikut dikunci: mereka tetap memakai token.
Akun default admin / admin123, bisa diganti lewat "login" di config.json.
"""
import hmac
import secrets
from pathlib import Path

from flask import (Blueprint, current_app, jsonify, redirect, render_template, request, session,
                   url_for)

bp = Blueprint("auth", __name__)

AKUN_DEFAULT = {"username": "admin", "password": "admin123"}


def secret_key(instance_path):
    """Kunci sesi disimpan di instance/ supaya login tidak hilang saat server dinyalakan ulang."""
    f = Path(instance_path) / "secret_key"
    if not f.exists():
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(secrets.token_hex(32))
    return f.read_text().strip()


def _cocok(username, password):
    akun = current_app.config.get("LOGIN") or AKUN_DEFAULT
    ok_u = hmac.compare_digest(username.encode(), str(akun.get("username", "")).encode())
    ok_p = hmac.compare_digest(password.encode(), str(akun.get("password", "")).encode())
    return ok_u and ok_p


def _tujuan_aman(nxt):
    return nxt if nxt and nxt.startswith("/ui") and not nxt.startswith("//") else url_for("ui.ringkasan")


@bp.before_app_request
def _wajib_login():
    p = request.path
    if not p.startswith("/ui") or p.startswith("/ui/static") or session.get("user"):
        return None
    if p.startswith("/ui/api/"):
        return jsonify({"ok": False, "error": "sesi berakhir, silakan login lagi"}), 401
    return redirect(url_for("auth.login", next=request.full_path.rstrip("?")))


@bp.route("/login", methods=["GET", "POST"])
def login():
    nxt = request.values.get("next", "")
    if session.get("user"):
        return redirect(_tujuan_aman(nxt))
    error, username = None, ""
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        if _cocok(username, request.form.get("password", "")):
            session.clear()
            session["user"] = username
            session.permanent = bool(request.form.get("ingat"))
            return redirect(_tujuan_aman(nxt))
        error = "Username atau password salah."
    return render_template("login.html", error=error, username=username, next=nxt), (401 if error else 200)


@bp.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("auth.login"))
