"""Endpoint yang dipanggil sistem lain: /oauth/token dan /v1/... (wajib token, kecuali health)."""
import json
import secrets
import time
from functools import wraps

from flask import Blueprint, current_app, g, jsonify, request
from werkzeug.security import check_password_hash

from . import laporan, layanan
from .db import get_db, reset_demo
from .jurnal import hari_ini
from .klien_keluar import lupakan_token
from .layanan import LayananError

bp = Blueprint("api", __name__)
UMUR_TOKEN = 900  # 15 menit


def err(status, pesan, **extra):
    return jsonify({"error": pesan, **extra}), status


# ------------------------------------------------------------------ log panggilan masuk
@bp.before_app_request
def _mulai_log():
    g.t0 = time.perf_counter()


@bp.after_app_request
def _catat_log(resp):
    p = request.path
    if not (p.startswith("/v1/") or p == "/oauth/token") or p == "/v1/health":
        return resp
    try:
        body = request.get_json(silent=True)
        if isinstance(body, dict) and "client_secret" in body:
            body = {**body, "client_secret": "***"}
        if body is None and request.form:
            body = {k: ("***" if k == "client_secret" else v) for k, v in request.form.items()}
        mitra = getattr(g, "client_id", None)
        if not mitra and isinstance(body, dict):
            mitra = body.get("client_id")
        resp_teks = resp.get_data(as_text=True) if not resp.direct_passthrough else ""
        if p == "/oauth/token" and resp.status_code == 200:
            resp_teks = json.dumps({"access_token": "***", "token_type": "Bearer", "expires_in": UMUR_TOKEN})
        get_db().execute(
            "INSERT INTO log_api (waktu, arah, mitra, metode, path, status_code, durasi_ms, req_body, resp_body) "
            "VALUES (?, 'masuk', ?, ?, ?, ?, ?, ?, ?)",
            (time.strftime("%Y-%m-%d %H:%M:%S"), mitra, request.method, request.full_path.rstrip("?"),
             resp.status_code, int((time.perf_counter() - g.get("t0", time.perf_counter())) * 1000),
             json.dumps(body, ensure_ascii=False)[:2000] if body is not None else None, resp_teks[:2000]))
    except Exception as e:  # log tidak boleh membuat respons gagal
        current_app.logger.warning("gagal mencatat log: %s", e)
    return resp


# ------------------------------------------------------------------ autentikasi
@bp.post("/oauth/token")
def token():
    data = request.get_json(silent=True) or request.form
    cid, secret = (data.get("client_id") or ""), (data.get("client_secret") or "")
    if not cid or not secret:
        return err(400, "client_id dan client_secret wajib diisi")
    db = get_db()
    row = db.execute("SELECT secret_hash FROM klien WHERE client_id = ?", (cid,)).fetchone()
    if row is None or not check_password_hash(row["secret_hash"], secret):
        return err(401, "client_id atau client_secret salah")
    tok = secrets.token_urlsafe(32)
    db.execute("DELETE FROM token WHERE kedaluwarsa < ?", (time.time(),))
    db.execute("INSERT INTO token (token, client_id, kedaluwarsa) VALUES (?,?,?)", (tok, cid, time.time() + UMUR_TOKEN))
    g.client_id = cid
    return jsonify({"access_token": tok, "token_type": "Bearer", "expires_in": UMUR_TOKEN})


def butuh_token(*boleh):
    """Cek token Bearer. Bila `boleh` diisi, hanya client_id tersebut yang diizinkan."""
    def deco(fn):
        @wraps(fn)
        def wrapper(*a, **kw):
            h = request.headers.get("Authorization", "")
            if not h.startswith("Bearer "):
                return err(401, "token tidak ada; kirim header Authorization: Bearer <token>")
            row = get_db().execute("SELECT client_id, kedaluwarsa FROM token WHERE token = ?", (h[7:].strip(),)).fetchone()
            if row is None:
                return err(401, "token tidak dikenal")
            if row["kedaluwarsa"] < time.time():
                return err(401, "token kedaluwarsa, minta token baru lewat POST /oauth/token")
            g.client_id = row["client_id"]
            if boleh and g.client_id not in boleh:
                return err(401, f"client {g.client_id} tidak berhak memanggil endpoint ini")
            return fn(*a, **kw)
        return wrapper
    return deco


def _jalankan(fungsi, status_ok=200):
    try:
        return jsonify(fungsi()), status_ok
    except LayananError as e:
        return jsonify(e.body()), e.status


def _json():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise LayananError(400, "body harus JSON objek dengan header Content-Type: application/json")
    return data


# ------------------------------------------------------------------ endpoint
@bp.get("/v1/health")
def health():
    return jsonify({"status": "ok", "sistem": "keuangan", "waktu": time.strftime("%Y-%m-%dT%H:%M:%S")})


@bp.post("/v1/invoice")
@butuh_token("crm")
def post_invoice():
    return _jalankan(lambda: layanan.buat_invoice(get_db(), g.client_id, _json()), 201)


@bp.get("/v1/invoice/<invoice_id>")
@butuh_token()
def get_invoice(invoice_id):
    return _jalankan(lambda: layanan.ambil_invoice(get_db(), invoice_id))


@bp.post("/v1/royalti")
@butuh_token("scm")
def post_royalti():
    return _jalankan(lambda: layanan.buat_utang(get_db(), g.client_id, "royalti", _json()), 201)


@bp.post("/v1/penggajian")
@butuh_token("hrm")
def post_penggajian():
    return _jalankan(lambda: layanan.buat_utang(get_db(), g.client_id, "gaji", _json()), 201)


@bp.post("/v1/tagihan-vendor")
@butuh_token("scm")
def post_tagihan_vendor():
    return _jalankan(lambda: layanan.buat_utang(get_db(), g.client_id, "vendor", _json()), 201)


def _periode():
    return layanan.cek_periode(request.args.get("periode") or current_app.config["PERIODE_DEMO"])


@bp.get("/v1/laporan/laba-rugi")
@butuh_token()
def get_laba_rugi():
    def f():
        d = laporan.laba_rugi(get_db(), _periode())
        d.pop("rincian")
        return d
    return _jalankan(f)


@bp.get("/v1/laporan/umur-piutang")
@butuh_token()
def get_umur_piutang():
    return _jalankan(lambda: laporan.umur_piutang(get_db(), layanan.cek_tanggal(request.args.get("tanggal") or hari_ini())))


@bp.get("/v1/laporan/neraca-saldo")
@butuh_token()
def get_neraca_saldo():
    return _jalankan(lambda: laporan.neraca_saldo(get_db(), _periode()))


@bp.get("/v1/laporan/neraca")
@butuh_token()
def get_neraca():
    return _jalankan(lambda: laporan.neraca(get_db(), _periode()))


@bp.get("/v1/laporan/arus-kas")
@butuh_token()
def get_arus_kas():
    return _jalankan(lambda: laporan.arus_kas(get_db(), _periode()))


@bp.post("/v1/demo/reset")
@butuh_token("demo")
def post_reset():
    reset_demo(get_db())
    lupakan_token()
    return jsonify({"status": "ok", "pesan": "data transaksi Keuangan direset ke data awal"})
