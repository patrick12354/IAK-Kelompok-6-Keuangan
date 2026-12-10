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
        self.panggilan.append((host, metode, path, json, headers or {}))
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
            # bentuk respons SCM asli (routes/integrations.py di repo scm_spotify)
            return Resp(200, {"status": "sukses", "pesan": "Berhasil", "data": {
                "id_pemasok": pid, "nama": "Nada Records", "status": "aktif",
                "rekening": {"bank": "Bank Simulasi", "nomor_rekening": "1100000001", "atas_nama": "PT Nada Records"}}})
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
    c = app.test_client()
    with c.session_transaction() as s:  # tampilan /ui butuh login; uji lain langsung masuk
        s["user"] = "admin"
    return c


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


def royalti_scm_body(**ubah):
    """Payload persis seperti build_finance_payload() di SCM (angka dikirim sebagai float)."""
    b = {"sumber": "SCM", "id_royalti": "ROY-0001", "periode": "2026-11",
         "pemasok": {"id_pemasok": "LBL-001", "nama": "Nusantara Records", "alamat": "Jl. Kemang Raya No. 12",
                     "email": "finance@nusantararecords.example",
                     "rekening": {"bank": "BCA", "nomor_rekening": "1234567890", "atas_nama": "PT Nusantara Records"}},
         "rincian": {"id_lagu": "TRK-0001", "judul_lagu": "Langit Jingga", "artis": "Raka Pratama", "negara": "ID",
                     "id_kontrak": "LIC-001", "jumlah_pemutaran": 10000, "tarif_per_pemutaran": 50.0,
                     "rumus": "10000 x 50 = 500000"},
         "total_royalti": 500000.0, "mata_uang": "IDR", "tanggal_pengajuan": "2026-12-01T10:15:00",
         "callback_status_url": "http://scm.test/v1/royalti/ROY-0001/status"}
    b.update(ubah)
    return b


def lisensi_body(**ubah):
    """Payload persis seperti build_license_purchase_payload() di SCM."""
    b = {"sumber": "SCM", "jenis": "pembelian_lisensi", "id_pembelian": "BLI-0001", "id_negosiasi": "NEG-0002",
         "pemasok": {"id_pemasok": "LBL-003", "nama": "Sora Sound Label", "alamat": "Jl. Malioboro No. 7",
                     "email": "admin@sorasound.example",
                     "rekening": {"bank": "BNI", "nomor_rekening": "0987654321", "atas_nama": "CV Sora Sound"}},
         "kontrak": {"id_kontrak": "LIC-008", "tanggal_mulai": "2026-12-24", "tanggal_berakhir": "2027-12-24",
                     "wilayah": ["ID", "MY"], "tarif_royalti": 58.0},
         "nominal": 15000000.0, "mata_uang": "IDR", "tanggal_pengajuan": f"{PERIODE}-08T10:00:00",
         "callback_status_url": "http://scm.test/v1/pembelian-lisensi/BLI-0001/status"}
    b.update(ubah)
    return b


PEGAWAI = [  # dua pegawai divisi SCM, sisanya digabung supaya total tetap Rp312.180.000
    {"id_pegawai": "EMP-001", "nama": "Andi Wijaya", "divisi": "SUP", "gaji_pokok": 15000000, "tunjangan": 3500000,
     "potongan": 850000, "total": 17650000},
    {"id_pegawai": "EMP-002", "nama": "Sinta Maharani", "divisi": "SUP", "gaji_pokok": 8000000, "tunjangan": 1500000,
     "potongan": 420000, "total": 9080000},
    {"id_pegawai": "EMP-LAIN", "nama": "Pegawai lain (20 orang)", "divisi": "-", "gaji_pokok": 285450000,
     "total": 285450000},
]


def gaji_body(**ubah):
    b = {"ref": f"GAJI-{PERIODE}", "periode": PERIODE, "jumlah_karyawan": 22, "jumlah": 312180000,
         "rincian_divisi": [{"divisi": k, "jumlah": v} for k, v in GAJI_DIVISI.items()]}
    b.update(ubah)
    return b


def vendor_body(**ubah):
    b = {"ref": f"CDN-{PERIODE}", "vendor": "CDN Simulasi", "periode": PERIODE, "jumlah": 45000000}
    b.update(ubah)
    return b
