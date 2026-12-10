"""Endpoint yang dipanggil sistem lain: /oauth/token dan /v1/... (wajib token, kecuali health).

Dua cara login diterima:
1. OAuth client credentials: POST /oauth/token lalu `Authorization: Bearer <access_token>` (15 menit).
2. Token tetap (API key): `Authorization: Bearer <client_secret>` atau `X-API-Key: <client_secret>`.
   Dipakai SCM, yang hanya mengenal satu token tetap (KEUANGAN_API_TOKEN di .env SCM).
"""
import hashlib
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
    if not (p.startswith("/v1/") or p == "/oauth/token") or p in ("/v1/health", "/health"):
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
        if resp.mimetype == "application/pdf":
            resp_teks = json.dumps({"file": "PDF", "nama": resp.headers.get("Content-Disposition", "")})
        else:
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


_api_key_cache = {}  # sha256(secret) -> client_id, supaya hash secret tidak dicek ulang tiap request


def _client_dari_api_key(db, kunci):
    """Token tetap = client_secret klien. Kembalikan client_id, atau None bila tidak cocok."""
    sidik = hashlib.sha256(kunci.encode()).hexdigest()
    if sidik in _api_key_cache:
        return _api_key_cache[sidik]
    for row in db.execute("SELECT client_id, secret_hash FROM klien"):
        if check_password_hash(row["secret_hash"], kunci):
            _api_key_cache[sidik] = row["client_id"]
            return row["client_id"]
    return None


def butuh_token(*boleh):
    """Cek token (OAuth atau token tetap). Bila `boleh` diisi, hanya client_id tersebut yang diizinkan."""
    def deco(fn):
        @wraps(fn)
        def wrapper(*a, **kw):
            h = request.headers.get("Authorization", "")
            kunci = h[7:].strip() if h.startswith("Bearer ") else request.headers.get("X-API-Key", "").strip()
            if not kunci:
                return err(401, "token tidak ada; kirim header Authorization: Bearer <token> atau X-API-Key")
            db = get_db()
            row = db.execute("SELECT client_id, kedaluwarsa FROM token WHERE token = ?", (kunci,)).fetchone()
            if row is not None:
                if row["kedaluwarsa"] < time.time():
                    return err(401, "token kedaluwarsa, minta token baru lewat POST /oauth/token")
                g.client_id = row["client_id"]
            else:
                g.client_id = _client_dari_api_key(db, kunci)
                if g.client_id is None:
                    return err(401, "token tidak dikenal")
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
@bp.get("/health")  # SCM mengecek KEUANGAN_HEALTH_PATH, bawaannya /health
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


# ------------------------------------------------------------------ unduh PDF dokumen sendiri
def _boleh_lihat(pengirim):
    """Dokumen hanya boleh diunduh oleh sistem yang mengirimnya (client demo boleh semua)."""
    return g.client_id in (pengirim, "demo")


@bp.get("/v1/invoice/<invoice_id>/pdf")
@butuh_token("crm", "demo")
def pdf_invoice(invoice_id):
    """Invoice PDF untuk CRM. Bisa pakai invoice_id (INV-2026-0001) atau ref CRM (SUB-0031-2026-12).
    Setelah lunas, PDF yang sama memuat bukti pembayarannya."""
    from . import pdf
    row = get_db().execute("SELECT invoice_id, pengirim FROM invoice WHERE invoice_id = ? OR ref = ? "
                           "ORDER BY invoice_id LIMIT 1", (invoice_id, invoice_id)).fetchone()
    if row is None:
        return err(404, f"invoice {invoice_id} tidak ditemukan")
    if not _boleh_lihat(row["pengirim"]):
        return err(401, f"invoice {invoice_id} bukan milik client {g.client_id}")
    return pdf.pdf_invoice(row["invoice_id"])


def _pdf_utang(jenis, utang_id):
    from . import pdf
    row = get_db().execute("SELECT utang_id, jenis, pengirim FROM utang WHERE utang_id = ? OR ref = ? LIMIT 1",
                           (utang_id, utang_id)).fetchone()
    if row is None or row["jenis"] != jenis:
        return err(404, f"{layanan.LABEL_JENIS[jenis]} {utang_id} tidak ditemukan")
    if not _boleh_lihat(row["pengirim"]):
        return err(401, f"{utang_id} bukan milik client {g.client_id}")
    return pdf.pdf_utang(row["utang_id"])


@bp.get("/v1/royalti/<utang_id>/pdf")
@butuh_token("scm", "demo")
def pdf_royalti(utang_id):
    """Voucher utang royalti, atau bukti pembayaran setelah dibayar."""
    return _pdf_utang("royalti", utang_id)


@bp.get("/v1/pembelian-lisensi/<utang_id>/pdf")
@butuh_token("scm", "demo")
def pdf_lisensi(utang_id):
    return _pdf_utang("lisensi", utang_id)


@bp.get("/v1/tagihan-vendor/<utang_id>/pdf")
@butuh_token("scm", "demo")
def pdf_vendor(utang_id):
    return _pdf_utang("vendor", utang_id)


@bp.get("/v1/penggajian/<utang_id>/pdf")
@butuh_token("hrm", "demo")
def pdf_penggajian(utang_id):
    return _pdf_utang("gaji", utang_id)


@bp.get("/v1/gaji/pdf")
@butuh_token("scm", "hrm", "demo")
def pdf_slip_gaji():
    """Slip gaji pribadi untuk menu Gaji Saya di SCM. ?id_pegawai= wajib, ?periode= opsional (default terbaru)."""
    from . import pdf
    pid, per = (request.args.get("id_pegawai") or "").strip(), request.args.get("periode")
    if not pid:
        return err(400, "parameter id_pegawai wajib diisi, contoh /v1/gaji/pdf?id_pegawai=EMP-011&periode=2026-12")
    if per:
        try:
            per = layanan.cek_periode(per)
        except LayananError as e:
            return jsonify(e.body()), e.status
    hasil = pdf.pdf_slip_gaji(pid, per)
    if hasil is None:
        return err(404, f"slip gaji {pid}" + (f" periode {per}" if per else "") + " tidak ditemukan; "
                   "pastikan HRM mengirim rincian_pegawai bersama penggajian")
    return hasil


@bp.post("/v1/royalti")
@butuh_token("scm")
def post_royalti():
    return _jalankan(lambda: layanan.buat_utang(get_db(), g.client_id, "royalti", _json()), 201)


@bp.post("/v1/pembelian-lisensi")
@butuh_token("scm")
def post_pembelian_lisensi():
    return _jalankan(lambda: layanan.buat_utang(get_db(), g.client_id, "lisensi", _json()), 201)


@bp.get("/v1/gaji")
@butuh_token("scm", "hrm")
def get_gaji():
    return _jalankan(lambda: layanan.gaji_pegawai(get_db(), request.args.get("id_pegawai")))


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
