import json
import sys
from pathlib import Path

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from keuangan import create_app, klien_keluar  # noqa: E402

PERIODE = "2026-12"


class Resp:
    def __init__(self, status, body):
        self.status_code = status
        self._body = body
        self.text = json.dumps(body)
        self.content = self.text.encode()

    def json(self):
        return self._body


class FakeMitra:
    """Pengganti jaringan: meniru CRM, SCM, HRM. `mati` berisi nama mitra yang sedang tidak bisa dihubungi."""

    def __init__(self):
        self.mati = set()
        self.panggilan = []
        self.tolak_secret = set()

    def __call__(self, metode, url, json=None, headers=None, timeout=None):
        host = url.split("//")[1].split(".")[0]  # http://crm.test/... -> crm
        path = "/" + url.split("//")[1].split("/", 1)[1]
        if host in self.mati:
            raise requests.ConnectionError("mati")
        self.panggilan.append((host, metode, path, json))
        if path == "/v1/health":
            return Resp(200, {"status": "ok"})
        if path == "/oauth/token":
            if host in self.tolak_secret:
                return Resp(401, {"error": "secret salah"})
            return Resp(200, {"access_token": f"tok-{host}", "token_type": "Bearer", "expires_in": 900})
        if path.startswith("/v1/pemasok/"):
            pid = path.rsplit("/", 1)[1]
            if pid == "LBL-099":
                return Resp(404, {"error": f"pemasok {pid} tidak ada"})
            return Resp(200, {"pemasok_id": pid, "nama": "Nada Records", "bank": "Bank Simulasi", "no_rekening": "1100000001"})
        return Resp(200, {"status": (json or {}).get("status")})

    def ke(self, host, path_awal):
        return [p for p in self.panggilan if p[0] == host and p[2].startswith(path_awal)]


@pytest.fixture
def mitra(monkeypatch):
    f = FakeMitra()
    monkeypatch.setattr(klien_keluar, "_http", f)
    klien_keluar.lupakan_token()
    return f


@pytest.fixture
def app(tmp_path, mitra):
    app = create_app({
        "DATABASE": str(tmp_path / "uji.db"),
        "KLIEN_MASUK": {"crm": "s-crm", "scm": "s-scm", "hrm": "s-hrm", "demo": "s-demo"},
        "MITRA": {m: {"base_url": f"http://{m}.test", "client_secret": "x"} for m in ("crm", "scm", "hrm")},
        "TESTING": True,
    })
    return app


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def tok(client):
    def _tok(cid):
        r = client.post("/oauth/token", json={"client_id": cid, "client_secret": f"s-{cid}"})
        assert r.status_code == 200, r.json
        return {"Authorization": f"Bearer {r.json['access_token']}"}
    return _tok


def invoice_body(**ubah):
    b = {"ref": f"SUB-0031-{PERIODE}", "langganan_id": "SUB-0031", "pelanggan_id": "CUST-0031",
         "nama_pelanggan": "Rina Ayu", "paket_id": "PLAN-FAM", "periode": PERIODE, "jumlah": 86990,
         "jatuh_tempo": f"{PERIODE}-07"}
    b.update(ubah)
    return b


def royalti_body(**ubah):
    b = {"ref": f"ROY-{PERIODE}-LBL-001", "periode": PERIODE, "pemasok_id": "LBL-001", "nama_pemasok": "Nada Records",
         "jumlah": 913800, "rincian": [{"konten_id": "TRK-0001", "jumlah_putar": 15230, "tarif": 60, "subtotal": 913800}]}
    b.update(ubah)
    return b


GAJI_DIVISI = {"ENG": 108900000, "KUR": 35750000, "LIS": 44550000, "SUP": 34430000, "MKT": 29700000,
               "FIN": 31350000, "HR": 27500000}


def gaji_body(**ubah):
    b = {"ref": f"GAJI-{PERIODE}", "periode": PERIODE, "jumlah_karyawan": 22, "jumlah": 312180000,
         "rincian_divisi": [{"divisi": k, "jumlah": v} for k, v in GAJI_DIVISI.items()]}
    b.update(ubah)
    return b


def vendor_body(**ubah):
    b = {"ref": f"CDN-{PERIODE}", "vendor": "CDN Simulasi", "periode": PERIODE, "jumlah": 45000000}
    b.update(ubah)
    return b
