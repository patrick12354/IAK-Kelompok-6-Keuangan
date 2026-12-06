"""Uji otomatis server Keuangan. Sistem lain diganti FakeMitra (lihat conftest.py).

    python -m pytest -q
"""
import time

from conftest import PERIODE, gaji_body, invoice_body, royalti_body, vendor_body


def neraca_saldo(client, tok):
    return client.get(f"/v1/laporan/neraca-saldo?periode={PERIODE}", headers=tok("crm")).json


# ------------------------------------------------------------------ token
def test_health_tanpa_token(client):
    r = client.get("/v1/health")
    assert r.status_code == 200 and r.json["status"] == "ok"


def test_token_dan_penolakan(client):
    assert client.post("/oauth/token", json={"client_id": "crm"}).status_code == 400
    assert client.post("/oauth/token", json={"client_id": "crm", "client_secret": "salah"}).status_code == 401
    r = client.post("/oauth/token", json={"client_id": "crm", "client_secret": "s-crm"})
    assert r.status_code == 200 and r.json["token_type"] == "Bearer" and r.json["expires_in"] == 900
    assert client.post("/v1/invoice", json=invoice_body()).status_code == 401
    assert client.post("/v1/invoice", json=invoice_body(), headers={"Authorization": "Bearer ngawur"}).status_code == 401


def test_token_kedaluwarsa(client, app, tok):
    h = tok("crm")
    with app.app_context():
        from keuangan.db import get_db
        get_db().execute("UPDATE token SET kedaluwarsa = ?", (time.time() - 1,))
    r = client.post("/v1/invoice", json=invoice_body(), headers=h)
    assert r.status_code == 401 and "kedaluwarsa" in r.json["error"]


def test_client_salah_ditolak(client, tok):
    assert client.post("/v1/invoice", json=invoice_body(), headers=tok("scm")).status_code == 401
    assert client.post("/v1/demo/reset", headers=tok("crm")).status_code == 401


# ------------------------------------------------------------------ invoice
def test_invoice_dibuat_dan_jurnal(client, tok):
    r = client.post("/v1/invoice", json=invoice_body(), headers=tok("crm"))
    assert r.status_code == 201
    assert r.json == {"invoice_id": "INV-2026-0001", "status": "belum_bayar"}
    g = client.get("/v1/invoice/INV-2026-0001", headers=tok("crm"))
    assert g.status_code == 200 and g.json["jumlah"] == 86990 and g.json["status"] == "belum_bayar"
    assert client.get("/v1/invoice/INV-2026-9999", headers=tok("crm")).status_code == 404
    ns = neraca_saldo(client, tok)
    assert ns["seimbang"]
    akun = {a["kode"]: a for a in ns["akun"]}
    assert akun["1-201"]["debit"] == 86990 and akun["4-101"]["kredit"] == 86990


def test_invoice_duplikat_409_membawa_id(client, tok):
    h = tok("crm")
    client.post("/v1/invoice", json=invoice_body(), headers=h)
    r = client.post("/v1/invoice", json=invoice_body(), headers=h)
    assert r.status_code == 409
    assert r.json["invoice_id"] == "INV-2026-0001" and "sudah tercatat" in r.json["error"]


def test_invoice_validasi_400(client, tok):
    h = tok("crm")
    kasus = [
        (invoice_body(jumlah=-5), "jumlah"),
        (invoice_body(jumlah=1.5), "jumlah"),
        (invoice_body(jumlah=True), "jumlah"),
        (invoice_body(periode="Desember"), "periode"),
        (invoice_body(jatuh_tempo="2026-13-40"), "jatuh_tempo"),
        ({k: v for k, v in invoice_body().items() if k != "langganan_id"}, "langganan_id"),
    ]
    for body, field in kasus:
        r = client.post("/v1/invoice", json=body, headers=h)
        assert r.status_code == 400 and field in r.json["error"], (body, r.json)
    assert client.post("/v1/invoice", data="bukan json", headers=h).status_code == 400


def test_bayar_invoice_mengaktifkan_langganan(client, tok, mitra):
    client.post("/v1/invoice", json=invoice_body(), headers=tok("crm"))
    r = client.post("/ui/api/invoice/INV-2026-0001/bayar")
    assert r.status_code == 200, r.json
    assert r.json["panggilan"]["ok"] and r.json["pembayaran_id"] == "PAY-2026-0001"
    put = mitra.ke("crm", "/v1/langganan/SUB-0031/status")
    assert put and put[-1][3]["status"] == "aktif" and put[-1][3]["invoice_id"] == "INV-2026-0001"
    assert client.get("/v1/invoice/INV-2026-0001", headers=tok("crm")).json["status"] == "lunas"
    # klik ganda tidak menghasilkan dua pembayaran
    assert client.post("/ui/api/invoice/INV-2026-0001/bayar").status_code == 409


def test_crm_mati_pembayaran_tetap_tersimpan_lalu_kirim_ulang(client, tok, mitra, app):
    client.post("/v1/invoice", json=invoice_body(), headers=tok("crm"))
    mitra.mati.add("crm")
    r = client.post("/ui/api/invoice/INV-2026-0001/bayar")
    assert r.status_code == 200
    assert not r.json["panggilan"]["ok"] and "tidak dapat dihubungi" in r.json["panggilan"]["pesan"]
    aid = r.json["panggilan"]["antrean_id"]
    assert client.get("/v1/invoice/INV-2026-0001", headers=tok("crm")).json["status"] == "lunas"
    # masih mati: kirim ulang gagal, percobaan bertambah
    assert not client.post(f"/ui/api/kirim-ulang/{aid}").json["ok"]
    mitra.mati.clear()
    k = client.post(f"/ui/api/kirim-ulang/{aid}").json
    assert k["ok"] and k["status_code"] == 200
    with app.app_context():
        from keuangan.db import get_db
        row = get_db().execute("SELECT status, percobaan FROM panggilan_keluar WHERE id = ?", (aid,)).fetchone()
        assert row["status"] == "berhasil" and row["percobaan"] == 3


def test_secret_mitra_ditolak(client, tok, mitra):
    client.post("/v1/invoice", json=invoice_body(), headers=tok("crm"))
    mitra.tolak_secret.add("crm")
    r = client.post("/ui/api/invoice/INV-2026-0001/bayar").json
    assert not r["panggilan"]["ok"] and "Secret untuk CRM ditolak" in r["panggilan"]["pesan"]


# ------------------------------------------------------------------ royalti, gaji, vendor
def test_royalti_validasi(client, tok):
    h = tok("scm")
    salah_total = royalti_body(jumlah=900000)
    assert client.post("/v1/royalti", json=salah_total, headers=h).status_code == 400
    salah_sub = royalti_body(rincian=[{"konten_id": "TRK-0001", "jumlah_putar": 10, "tarif": 60, "subtotal": 999}], jumlah=999)
    assert client.post("/v1/royalti", json=salah_sub, headers=h).status_code == 400
    assert client.post("/v1/royalti", json=royalti_body(rincian=[]), headers=h).status_code == 400


def test_royalti_bayar_dengan_rekening_scm(client, tok, mitra):
    r = client.post("/v1/royalti", json=royalti_body(), headers=tok("scm"))
    assert r.status_code == 201 and r.json["status"] == "menunggu_bayar"
    assert client.post("/v1/royalti", json=royalti_body(), headers=tok("scm")).status_code == 409
    rek = client.get(f"/ui/api/utang/ROY-{PERIODE}-LBL-001/rekening")
    assert rek.status_code == 200 and "1100000001" in rek.json["rekening"]
    b = client.post(f"/ui/api/utang/ROY-{PERIODE}-LBL-001/bayar").json
    assert b["status"] == "dibayar" and "1100000001" in b["rekening_tujuan"] and b["panggilan"]["ok"]
    assert mitra.ke("scm", f"/v1/royalti/ROY-{PERIODE}-LBL-001/status")[-1][3]["status"] == "dibayar"


def test_royalti_tanpa_rekening_tidak_bisa_dibayar(client, tok, mitra):
    client.post("/v1/royalti", json=royalti_body(ref="ROY-X", pemasok_id="LBL-099"), headers=tok("scm"))
    r = client.post("/ui/api/utang/ROY-X/bayar")
    assert r.status_code == 502 and "Rekening" in r.json["error"]
    mitra.mati.add("scm")
    client.post("/v1/royalti", json=royalti_body(), headers=tok("scm"))
    assert client.post(f"/ui/api/utang/ROY-{PERIODE}-LBL-001/bayar").status_code == 502
    ns = neraca_saldo(client, tok)
    kas = next(a for a in ns["akun"] if a["kode"] == "1-101")
    assert kas["debit"] == 2_000_000_000  # tidak ada kas keluar


def test_penggajian_dan_vendor(client, tok, mitra):
    assert client.post("/v1/penggajian", json=gaji_body(jumlah=1), headers=tok("hrm")).status_code == 400
    r = client.post("/v1/penggajian", json=gaji_body(), headers=tok("hrm"))
    assert r.status_code == 201 and r.json["utang_id"] == f"GAJI-{PERIODE}"
    # bentuk rincian_divisi berupa objek juga diterima
    from conftest import GAJI_DIVISI
    r2 = client.post("/v1/penggajian", json=gaji_body(ref="GAJI-LAIN", rincian_divisi=GAJI_DIVISI), headers=tok("hrm"))
    assert r2.status_code == 201
    assert client.post("/v1/tagihan-vendor", json=vendor_body(), headers=tok("scm")).status_code == 201
    b = client.post(f"/ui/api/utang/GAJI-{PERIODE}/bayar").json
    assert b["panggilan"]["ok"] and mitra.ke("hrm", f"/v1/penggajian/GAJI-{PERIODE}/status")
    v = client.post(f"/ui/api/utang/CDN-{PERIODE}/bayar").json
    assert v["status"] == "dibayar" and v["panggilan"] is None


# ------------------------------------------------------------------ fitur A: jatuh tempo
def test_cek_jatuh_tempo_menangguhkan_lalu_pulih(client, tok, mitra):
    client.post("/v1/invoice", json=invoice_body(), headers=tok("crm"))
    r = client.post("/ui/api/jatuh-tempo", json={"tanggal": f"{PERIODE}-10"}).json
    assert [x["invoice_id"] for x in r["diproses"]] == ["INV-2026-0001"]
    assert mitra.ke("crm", "/v1/langganan/SUB-0031/status")[-1][3]["status"] == "ditangguhkan"
    # idempoten: menekan dua kali tidak mengirim panggilan ganda
    n = len(mitra.panggilan)
    assert client.post("/ui/api/jatuh-tempo", json={"tanggal": f"{PERIODE}-10"}).json["diproses"] == []
    assert len(mitra.panggilan) == n
    up = client.get(f"/v1/laporan/umur-piutang?tanggal={PERIODE}-10", headers=tok("crm")).json
    assert up["kelompok"][1]["banyak"] == 1 and up["total"] == 86990
    # invoice terlambat tetap bisa dibayar, langganan pulih
    client.post("/ui/api/invoice/INV-2026-0001/bayar")
    assert mitra.ke("crm", "/v1/langganan/SUB-0031/status")[-1][3]["status"] == "aktif"


# ------------------------------------------------------------------ fitur B: skenario lengkap proposal
def test_skenario_lengkap_cocok_dengan_proposal(client, tok):
    client.post("/v1/invoice", json=invoice_body(), headers=tok("crm"))
    client.post("/v1/royalti", json=royalti_body(), headers=tok("scm"))
    client.post("/v1/penggajian", json=gaji_body(), headers=tok("hrm"))
    client.post("/v1/tagihan-vendor", json=vendor_body(), headers=tok("scm"))

    lr = client.get(f"/v1/laporan/laba-rugi?periode={PERIODE}", headers=tok("crm")).json
    assert lr == {"periode": PERIODE, "pendapatan": 86990,
                  "beban": {"royalti": 913800, "gaji": 312180000, "cdn": 45000000},
                  "total_beban": 358093800, "laba_rugi": -358006810}

    for url in ["/ui/api/invoice/INV-2026-0001/bayar", f"/ui/api/utang/ROY-{PERIODE}-LBL-001/bayar",
                f"/ui/api/utang/GAJI-{PERIODE}/bayar", f"/ui/api/utang/CDN-{PERIODE}/bayar"]:
        assert client.post(url).status_code == 200, url

    ns = neraca_saldo(client, tok)
    assert ns["seimbang"] and ns["total_debit"] == 2_000_086_990
    kas = next(a for a in ns["akun"] if a["kode"] == "1-101")
    assert kas["debit"] == 1_641_993_190

    nr = client.get(f"/v1/laporan/neraca?periode={PERIODE}", headers=tok("crm")).json
    assert nr["seimbang"] and nr["total_aset"] == 1_641_993_190 and nr["total_kewajiban"] == 0

    ak = client.get(f"/v1/laporan/arus-kas?periode={PERIODE}", headers=tok("crm")).json
    assert ak["saldo_awal"] == 2_000_000_000 and ak["total_masuk"] == 86990
    assert ak["total_keluar"] == 358093800 and ak["saldo_akhir"] == 1_641_993_190 and ak["cocok_dengan_buku_besar"]


def test_laporan_periode_salah(client, tok):
    assert client.get("/v1/laporan/laba-rugi?periode=2026-13", headers=tok("crm")).status_code == 400


# ------------------------------------------------------------------ reset dan log
def test_reset_demo_mengembalikan_nomor_urut(client, tok):
    client.post("/v1/invoice", json=invoice_body(), headers=tok("crm"))
    r = client.post("/v1/demo/reset", headers=tok("demo"))
    assert r.status_code == 200
    r = client.post("/v1/invoice", json=invoice_body(), headers=tok("crm"))
    assert r.json["invoice_id"] == "INV-2026-0001"
    ns = neraca_saldo(client, tok)
    assert ns["seimbang"] and ns["total_debit"] == 2_000_086_990


def test_log_mencatat_masuk_dan_keluar(client, tok, app):
    client.post("/v1/invoice", json=invoice_body(), headers=tok("crm"))
    client.post("/ui/api/invoice/INV-2026-0001/bayar")
    with app.app_context():
        from keuangan.db import get_db
        rows = get_db().execute("SELECT arah, mitra, metode, path, status_code, req_body FROM log_api").fetchall()
    masuk = [r for r in rows if r["arah"] == "masuk" and r["path"] == "/v1/invoice"]
    keluar = [r for r in rows if r["arah"] == "keluar" and "/langganan/" in r["path"]]
    assert masuk and masuk[0]["mitra"] == "crm" and masuk[0]["status_code"] == 201
    assert keluar and keluar[0]["status_code"] == 200
    assert all("s-crm" not in (r["req_body"] or "") for r in rows)  # secret tidak bocor ke log


def test_halaman_ui_terbuka(client, tok):
    client.post("/v1/invoice", json=invoice_body(), headers=tok("crm"))
    client.post("/v1/royalti", json=royalti_body(), headers=tok("scm"))
    for url in ["/ui/", "/ui/invoice", "/ui/invoice/INV-2026-0001", "/ui/utang/royalti", "/ui/utang/gaji",
                "/ui/utang/vendor", f"/ui/utang/detail/ROY-{PERIODE}-LBL-001", "/ui/jurnal", "/ui/buku-besar?akun=1-201",
                "/ui/log", "/ui/api-docs"] + [f"/ui/laporan?tab={t}" for t in
                                              ["laba-rugi", "neraca-saldo", "neraca", "arus-kas", "umur-piutang"]]:
        assert client.get(url).status_code == 200, url
    assert client.get("/ui/invoice/TIDAK-ADA").status_code == 404


def test_indikator_koneksi(client, mitra):
    mitra.mati.add("hrm")
    r = {h["mitra"]: h["ok"] for h in client.get("/ui/api/koneksi").json}
    assert r == {"crm": True, "scm": True, "hrm": False}
