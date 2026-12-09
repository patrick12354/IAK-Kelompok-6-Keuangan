"""Client untuk memanggil CRM, SCM, dan HRM.

- Satu token per mitra, diperbarui bila umurnya lewat 15 menit atau mitra membalas 401.
- Mitra yang tidak memakai OAuth (SCM) memakai token tetap: client_secret di config langsung
  dikirim sebagai `Authorization: Bearer <token>` dan `X-API-Key`, tanpa POST /oauth/token.
- Timeout 5 detik. Kegagalan tidak membatalkan transaksi lokal; panggilan disimpan di
  tabel panggilan_keluar dan bisa dikirim ulang dari tampilan.
- Setiap panggilan (termasuk permintaan token) dicatat di log_api.
"""
import json
import threading
import time
from dataclasses import dataclass, field

import requests
from flask import current_app

NAMA = {"crm": "CRM", "scm": "SCM", "hrm": "HRM"}
TIMEOUT = 5
HEADER_DASAR = {"ngrok-skip-browser-warning": "true", "Accept": "application/json"}

# Cara login ke mitra: "oauth" (minta token dulu) atau "token" (token tetap). Bisa diubah lewat
# config mitra.<peran>.auth. SCM (repo scm_spotify) hanya mengenal token tetap SCM_API_TOKEN.
AUTH_BAWAAN = {"crm": "oauth", "scm": "token", "hrm": "oauth"}

_token_cache = {}  # mitra -> (token, kedaluwarsa_epoch)
_lock = threading.Lock()


class GagalPanggil(Exception):
    def __init__(self, pesan, status_code=None):
        super().__init__(pesan)
        self.pesan = pesan
        self.status_code = status_code


@dataclass
class Hasil:
    ok: bool
    status_code: int | None = None
    data: dict = field(default_factory=dict)
    pesan: str = ""
    antrean_id: int | None = None

    def ringkas(self):
        return {"ok": self.ok, "status_code": self.status_code, "pesan": self.pesan, "antrean_id": self.antrean_id}


def _http(metode, url, **kw):
    """Titik tunggal ke jaringan; diganti (monkeypatch) di pengujian."""
    return requests.request(metode, url, **kw)


def _sekarang():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _potong(teks, n=2000):
    if teks is None:
        return None
    return teks if len(teks) <= n else teks[:n] + " ...(dipotong)"


def _log(conn, mitra, metode, path, status_code, durasi_ms, req_body, resp_body):
    conn.execute("INSERT INTO log_api (waktu, arah, mitra, metode, path, status_code, durasi_ms, req_body, resp_body) "
                 "VALUES (?, 'keluar', ?, ?, ?, ?, ?, ?, ?)",
                 (_sekarang(), mitra, metode, path, status_code, durasi_ms, _potong(req_body), _potong(resp_body)))


def _cfg(mitra):
    return current_app.config["MITRA"].get(mitra) or {}


def _kirim(conn, mitra, metode, path, body=None, token=None, catat=True):
    base = (_cfg(mitra).get("base_url") or "").rstrip("/")
    headers = dict(HEADER_DASAR)
    if token:
        headers["Authorization"] = f"Bearer {token}"
        if cara_auth(mitra) == "token":
            headers["X-API-Key"] = token
    req_teks = json.dumps(body, ensure_ascii=False) if body is not None else None
    if path == "/oauth/token" and body:
        req_teks = json.dumps({**body, "client_secret": "***"})
    t0 = time.perf_counter()
    try:
        r = _http(metode, base + path, json=body, headers=headers, timeout=TIMEOUT)
    except requests.Timeout:
        if catat:
            _log(conn, mitra, metode, path, None, int((time.perf_counter() - t0) * 1000), req_teks, "timeout")
        raise GagalPanggil(f"{NAMA[mitra]} tidak dapat dihubungi (timeout {TIMEOUT} detik)")
    except requests.RequestException as e:
        if catat:
            _log(conn, mitra, metode, path, None, int((time.perf_counter() - t0) * 1000), req_teks, f"koneksi gagal: {e.__class__.__name__}")
        raise GagalPanggil(f"{NAMA[mitra]} tidak dapat dihubungi")
    if catat:
        _log(conn, mitra, metode, path, r.status_code, int((time.perf_counter() - t0) * 1000), req_teks, r.text)
    return r


def cara_auth(mitra):
    return (_cfg(mitra).get("auth") or AUTH_BAWAAN.get(mitra, "oauth")).lower()


def _ambil_token(conn, mitra, paksa=False):
    if cara_auth(mitra) == "token":
        tok = _cfg(mitra).get("client_secret") or _cfg(mitra).get("api_token")
        if not tok:
            raise GagalPanggil(f"Token API {NAMA[mitra]} belum diisi di config")
        return tok
    with _lock:
        tok = _token_cache.get(mitra)
        if tok and not paksa and tok[1] - 30 > time.time():
            return tok[0]
    body = {"client_id": current_app.config["CLIENT_ID_SENDIRI"], "client_secret": _cfg(mitra).get("client_secret", "")}
    r = _kirim(conn, mitra, "POST", "/oauth/token", body)
    if r.status_code in (400, 401):
        raise GagalPanggil(f"Secret untuk {NAMA[mitra]} ditolak, cek konfigurasi", r.status_code)
    if r.status_code >= 300:
        raise GagalPanggil(f"{NAMA[mitra]} tidak dapat dihubungi (token {r.status_code})", r.status_code)
    try:
        data = r.json()
        token = data["access_token"]
        umur = int(data.get("expires_in", 900))
    except (ValueError, KeyError, TypeError):
        raise GagalPanggil(f"Respons token dari {NAMA[mitra]} tidak dikenali")
    with _lock:
        _token_cache[mitra] = (token, time.time() + umur)
    return token


def lupakan_token(mitra=None):
    with _lock:
        if mitra:
            _token_cache.pop(mitra, None)
        else:
            _token_cache.clear()


def _pesan_error(r, mitra):
    try:
        j = r.json()
        isi = j.get("error") or j.get("pesan")  # SCM memakai {"status": "gagal", "pesan": ...}
    except (ValueError, AttributeError):
        isi = None
    n = NAMA[mitra]
    if r.status_code == 401:
        return f"{'Token API' if cara_auth(mitra) == 'token' else 'Secret'} untuk {n} ditolak, cek konfigurasi"
    if r.status_code == 404:
        return f"{n}: {isi or 'data tidak ditemukan'} (404)"
    if r.status_code >= 500:
        return f"{n} tidak dapat dihubungi ({r.status_code})"
    return f"{n} menolak: {isi or r.text[:150]} ({r.status_code})"


def panggil(conn, mitra, metode, path, body=None, *, antrekan=True, keterangan=None, antrean_id=None):
    """Panggil mitra. Bila gagal dan antrekan=True, simpan ke panggilan_keluar untuk Kirim ulang."""
    hasil = Hasil(ok=False)
    if not (_cfg(mitra).get("base_url")):
        hasil.pesan = f"Alamat {NAMA[mitra]} belum dikonfigurasi"
    else:
        try:
            token = _ambil_token(conn, mitra)
            r = _kirim(conn, mitra, metode, path, body, token)
            if r.status_code == 401 and cara_auth(mitra) == "oauth":  # token kedaluwarsa di sisi mitra: minta baru sekali
                token = _ambil_token(conn, mitra, paksa=True)
                r = _kirim(conn, mitra, metode, path, body, token)
            hasil.status_code = r.status_code
            if 200 <= r.status_code < 300:
                hasil.ok = True
                try:
                    hasil.data = r.json() if r.content else {}
                except ValueError:
                    hasil.data = {}
            else:
                hasil.pesan = _pesan_error(r, mitra)
        except GagalPanggil as e:
            hasil.pesan = e.pesan
            hasil.status_code = e.status_code

    sekarang = _sekarang()
    body_teks = json.dumps(body, ensure_ascii=False) if body is not None else None
    if antrean_id is not None:
        conn.execute("UPDATE panggilan_keluar SET status = ?, percobaan = percobaan + 1, error_terakhir = ?, "
                     "diperbarui_pada = ? WHERE id = ?",
                     ("berhasil" if hasil.ok else "gagal", None if hasil.ok else hasil.pesan, sekarang, antrean_id))
        hasil.antrean_id = antrean_id
    elif not hasil.ok and antrekan:
        cur = conn.execute("INSERT INTO panggilan_keluar (tujuan, metode, path, body, keterangan, status, percobaan, "
                           "error_terakhir, dibuat_pada, diperbarui_pada) VALUES (?,?,?,?,?, 'gagal', 1, ?, ?, ?)",
                           (mitra, metode, path, body_teks, keterangan, hasil.pesan, sekarang, sekarang))
        hasil.antrean_id = cur.lastrowid
    return hasil


def kirim_ulang(conn, antrean_id):
    row = conn.execute("SELECT * FROM panggilan_keluar WHERE id = ?", (antrean_id,)).fetchone()
    if row is None:
        return None
    body = json.loads(row["body"]) if row["body"] else None
    return panggil(conn, row["tujuan"], row["metode"], row["path"], body, antrean_id=antrean_id)


def cek_health(mitra):
    """Untuk indikator koneksi. Tidak dicatat di log supaya log tidak penuh."""
    base = (_cfg(mitra).get("base_url") or "").rstrip("/")
    if not base:
        return {"mitra": mitra, "ok": False, "pesan": "belum dikonfigurasi"}
    t0 = time.perf_counter()
    try:
        r = _http("GET", base + "/v1/health", headers=HEADER_DASAR, timeout=3)
        return {"mitra": mitra, "ok": r.status_code == 200, "status_code": r.status_code,
                "ms": int((time.perf_counter() - t0) * 1000)}
    except requests.RequestException:
        return {"mitra": mitra, "ok": False, "pesan": "tidak dapat dihubungi"}
