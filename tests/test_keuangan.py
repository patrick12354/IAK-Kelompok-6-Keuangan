"""Uji otomatis server Keuangan. Sistem lain diganti FakeMitra (lihat conftest.py).

    python -m pytest -q
"""
import time

from conftest import (PEGAWAI, PERIODE, gaji_body, invoice_body, lisensi_body, royalti_body, royalti_scm_body,
                      vendor_body)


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
                  "beban": {"royalti": 913800, "gaji": 312180000, "cdn": 45000000, "lisensi": 0},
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
    client.post("/v1/pembelian-lisensi", json=lisensi_body(), headers=tok("scm"))
    client.post("/v1/penggajian", json=gaji_body(rincian_pegawai=PEGAWAI), headers=tok("hrm"))
    for url in ["/ui/", "/ui/invoice", "/ui/invoice/INV-2026-0001", "/ui/utang/royalti", "/ui/utang/gaji",
                "/ui/utang/vendor", "/ui/utang/lisensi", f"/ui/utang/detail/ROY-{PERIODE}-LBL-001",
                "/ui/utang/detail/BLI-0001", f"/ui/utang/detail/GAJI-{PERIODE}", "/ui/jurnal", "/ui/buku-besar?akun=1-201",
                "/ui/log", "/ui/api-docs"] + [f"/ui/laporan?tab={t}" for t in
                                              ["laba-rugi", "neraca-saldo", "neraca", "arus-kas", "umur-piutang"]]:
        assert client.get(url).status_code == 200, url
    assert client.get("/ui/invoice/TIDAK-ADA").status_code == 404


def test_indikator_koneksi(client, mitra):
    mitra.mati.add("hrm")
    r = {h["mitra"]: h["ok"] for h in client.get("/ui/api/koneksi").json}
    assert r == {"crm": True, "scm": True, "hrm": False}


# ------------------------------------------------------------------ integrasi SCM (repo scm_spotify)
SCM_TETAP = {"Authorization": "Bearer s-scm"}  # SCM memakai token tetap KEUANGAN_API_TOKEN, tanpa /oauth/token


def test_scm_boleh_token_tetap(client):
    r = client.post("/v1/royalti", json=royalti_scm_body(), headers=SCM_TETAP)
    assert r.status_code == 201, r.json
    assert r.json["id_tagihan"] == "ROY-0001"  # field yang dibaca SCM sebagai nomor tagihan
    assert client.post("/v1/pembelian-lisensi", json=lisensi_body(), headers={"X-API-Key": "s-scm"}).status_code == 201
    assert client.post("/v1/royalti", json=royalti_scm_body(id_royalti="ROY-9"), headers={"Authorization": "Bearer salah"}).status_code == 401
    # token tetap tetap terikat ke client: secret CRM tidak boleh mengirim royalti
    assert client.post("/v1/royalti", json=royalti_scm_body(id_royalti="ROY-9"), headers={"Authorization": "Bearer s-crm"}).status_code == 401
    assert client.get("/health").status_code == 200


def test_royalti_format_scm_dibayar_tanpa_ambil_rekening(client, mitra):
    client.post("/v1/royalti", json=royalti_scm_body(), headers=SCM_TETAP)
    dup = client.post("/v1/royalti", json=royalti_scm_body(), headers=SCM_TETAP)
    assert dup.status_code == 409 and dup.json["id_tagihan"] == "ROY-0001"
    salah = royalti_scm_body(id_royalti="ROY-0002", total_royalti=999.0)
    assert client.post("/v1/royalti", json=salah, headers=SCM_TETAP).status_code == 400
    b = client.post("/ui/api/utang/ROY-0001/bayar").json
    assert b["status"] == "dibayar" and b["rekening_tujuan"] == "BCA 1234567890 a.n. PT Nusantara Records"
    assert not mitra.ke("scm", "/v1/pemasok/")  # rekening sudah ada di tagihan
    assert not mitra.ke("scm", "/oauth/token")  # SCM tidak punya OAuth
    host, metode, path, body, headers = mitra.ke("scm", "/v1/royalti/ROY-0001/status")[-1]
    assert metode == "PUT" and body["status"] == "dibayar" and body["referensi_pembayaran"] == b["pembayaran_id"]
    assert body["tanggal_bayar"] and headers["Authorization"] == "Bearer x" and headers["X-API-Key"] == "x"


def test_rekening_dari_respons_scm_bersarang(client, tok):
    client.post("/v1/royalti", json=royalti_body(), headers=tok("scm"))  # format lama: tanpa rekening
    rek = client.get(f"/ui/api/utang/ROY-{PERIODE}-LBL-001/rekening").json
    assert rek["rekening"] == "Bank Simulasi 1100000001 a.n. PT Nada Records"


def test_pembelian_lisensi(client, tok, mitra):
    assert client.post("/v1/pembelian-lisensi", json=lisensi_body(nominal=0), headers=SCM_TETAP).status_code == 400
    assert client.post("/v1/pembelian-lisensi", json=lisensi_body(pemasok="LBL-003"), headers=SCM_TETAP).status_code == 400
    assert client.post("/v1/pembelian-lisensi", json=lisensi_body(), headers=tok("hrm")).status_code == 401
    r = client.post("/v1/pembelian-lisensi", json=lisensi_body(), headers=SCM_TETAP)
    assert r.status_code == 201 and r.json["id_tagihan"] == "BLI-0001"
    lr = client.get(f"/v1/laporan/laba-rugi?periode={PERIODE}", headers=tok("crm")).json
    assert lr["beban"]["lisensi"] == 15_000_000
    b = client.post("/ui/api/utang/BLI-0001/bayar").json
    assert b["status"] == "dibayar" and "0987654321" in b["rekening_tujuan"] and b["panggilan"]["ok"]
    assert mitra.ke("scm", "/v1/pembelian-lisensi/BLI-0001/status")[-1][3]["status"] == "dibayar"
    ns = neraca_saldo(client, tok)
    assert ns["seimbang"]
    kas = next(a for a in ns["akun"] if a["kode"] == "1-101")
    assert kas["debit"] == 2_000_000_000 - 15_000_000
    ak = client.get(f"/v1/laporan/arus-kas?periode={PERIODE}", headers=tok("crm")).json
    assert any("lisensi" in str(x).lower() for x in ak.values())


def test_gaji_per_pegawai_untuk_scm(client, tok):
    salah = [dict(PEGAWAI[0], total=1), *PEGAWAI[1:]]
    assert client.post("/v1/penggajian", json=gaji_body(rincian_pegawai=salah), headers=tok("hrm")).status_code == 400
    kurang = PEGAWAI[:2]
    assert client.post("/v1/penggajian", json=gaji_body(rincian_pegawai=kurang), headers=tok("hrm")).status_code == 400
    assert client.post("/v1/penggajian", json=gaji_body(rincian_pegawai=PEGAWAI), headers=tok("hrm")).status_code == 201

    assert client.get("/v1/gaji", headers=SCM_TETAP).status_code == 400
    assert client.get("/v1/gaji?id_pegawai=EMP-002", headers=tok("crm")).status_code == 401
    r = client.get("/v1/gaji?id_pegawai=EMP-002", headers=SCM_TETAP).json
    assert r["total"] == 1
    slip = r["data"][0]
    assert slip["periode"] == PERIODE and slip["total"] == 9_080_000 and slip["status_bayar"] == "belum dibayar"
    client.post(f"/ui/api/utang/GAJI-{PERIODE}/bayar")
    assert client.get("/v1/gaji?id_pegawai=EMP-002", headers=SCM_TETAP).json["data"][0]["status_bayar"] == "dibayar"
    assert client.get("/v1/gaji?id_pegawai=EMP-999", headers=SCM_TETAP).json == {"id_pegawai": "EMP-999", "total": 0, "data": []}


def test_database_lama_dimigrasi(tmp_path, mitra):
    """Database sebelum revisi SCM (CHECK jenis tanpa 'lisensi') diperbarui tanpa kehilangan data."""
    import sqlite3
    from keuangan import create_app
    from keuangan.db import SKEMA
    lama = (SKEMA.replace(",'lisensi'", "").replace("    rekening_tujuan TEXT,\n    status", "    status"))
    db = tmp_path / "lama.db"
    c = sqlite3.connect(db)
    c.executescript(lama)
    c.execute("INSERT INTO utang (utang_id, jenis, pengirim, ref, pihak_id, nama_pihak, periode, jumlah, status, dibuat_pada) "
              "VALUES ('ROY-L', 'royalti', 'scm', 'ROY-L', 'LBL-001', 'Lama', '2026-12', 1000, 'menunggu_bayar', '2026-12-01')")
    c.execute("INSERT INTO utang_rincian (utang_id, kode, subtotal) VALUES ('ROY-L', 'TRK-1', 1000)")
    c.commit()
    assert "'lisensi'" not in c.execute("SELECT sql FROM sqlite_master WHERE name='utang'").fetchone()[0]
    c.close()
    app = create_app({"DATABASE": str(db), "KLIEN_MASUK": {"scm": "s-scm", "crm": "s-crm"},
                      "MITRA": {m: {"base_url": f"http://{m}.test", "client_secret": "x"} for m in ("crm", "scm", "hrm")}})
    cl = app.test_client()
    assert cl.post("/v1/pembelian-lisensi", json=lisensi_body(), headers=SCM_TETAP).status_code == 201
    c = sqlite3.connect(db)
    assert c.execute("SELECT COUNT(*) FROM utang").fetchone()[0] == 2
    assert c.execute("SELECT COUNT(*) FROM utang_rincian WHERE utang_id = 'ROY-L'").fetchone()[0] == 1
    assert c.execute("SELECT COUNT(*) FROM akun WHERE kode IN ('2-104', '5-104')").fetchone()[0] == 2
    assert c.execute("PRAGMA foreign_key_check").fetchall() == []
    c.close()


# ------------------------------------------------------------------ login tampilan web
def test_login_wajib_untuk_ui_tapi_tidak_untuk_api(app):
    c = app.test_client()
    r = c.get("/ui/jurnal")
    assert r.status_code == 302 and "/login" in r.headers["Location"]
    assert c.post("/ui/api/jatuh-tempo").status_code == 401
    assert c.get("/v1/health").status_code == 200  # API kelompok lain tetap pakai token, bukan login


def test_login_admin_dan_logout(app):
    c = app.test_client()
    assert c.post("/login", data={"username": "admin", "password": "salah"}).status_code == 401
    r = c.post("/login", data={"username": "admin", "password": "admin123", "next": "/ui/jurnal"})
    assert r.status_code == 302 and r.headers["Location"].endswith("/ui/jurnal")
    assert c.get("/ui/jurnal").status_code == 200
    c.post("/logout")
    assert c.get("/ui/jurnal").status_code == 302


# ------------------------------------------------------------------ unduh PDF
def test_semua_pdf_bisa_diunduh(client, tok):
    client.post("/v1/invoice", json=invoice_body(), headers=tok("crm"))
    client.post("/v1/royalti", json=royalti_body(), headers=tok("scm"))
    client.post("/v1/pembelian-lisensi", json=lisensi_body(), headers=tok("scm"))
    client.post("/v1/penggajian", json=gaji_body(rincian_pegawai=PEGAWAI), headers=tok("hrm"))
    client.post("/ui/api/invoice/INV-2026-0001/bayar")
    urls = ["/ui/pdf/invoice/INV-2026-0001", f"/ui/pdf/utang/ROY-{PERIODE}-LBL-001", "/ui/pdf/utang/BLI-0001",
            f"/ui/pdf/utang/GAJI-{PERIODE}", "/ui/pdf/jurnal", f"/ui/pdf/jurnal?periode={PERIODE}",
            "/ui/pdf/buku-besar", "/ui/pdf/buku-besar?akun=1-101", f"/ui/pdf/rekap?periode={PERIODE}"]
    urls += [f"/ui/pdf/laporan/{j}" for j in ["laba-rugi", "neraca-saldo", "neraca", "arus-kas", "umur-piutang"]]
    for url in urls:
        r = client.get(url)
        assert r.status_code == 200 and r.mimetype == "application/pdf" and r.data[:5] == b"%PDF-", url
        assert "attachment" in r.headers["Content-Disposition"], url
    assert client.get("/ui/pdf/invoice/TIDAK-ADA").status_code == 404
    assert client.get("/ui/pdf/laporan/ngawur").status_code == 404
    assert client.get("/ui/pdf/buku-besar?akun=9-999").status_code == 404


def test_pdf_butuh_login(app):
    r = app.test_client().get("/ui/pdf/rekap")
    assert r.status_code == 302 and "/login" in r.headers["Location"]


# ------------------------------------------------------------------ bayar semua
def test_bayar_semua_invoice(client, tok, mitra):
    for i in (31, 32, 33):
        client.post("/v1/invoice", json=invoice_body(ref=f"SUB-00{i}-{PERIODE}", langganan_id=f"SUB-00{i}"),
                    headers=tok("crm"))
    client.post("/ui/api/invoice/INV-2026-0002/bayar")  # satu sudah lunas lebih dulu
    r = client.post("/ui/api/invoice/bayar-semua").json
    assert r["dibayar"] == ["INV-2026-0001", "INV-2026-0003"] and r["gagal"] == [] and r["total"] == 2 * 86990
    assert len(mitra.ke("crm", "/v1/langganan/")) == 3  # tiap invoice memberi tahu CRM
    assert client.get("/ui/invoice").status_code == 200
    assert client.post("/ui/api/invoice/bayar-semua").json["jumlah"] == 0


def test_bayar_semua_utang_lanjut_walau_satu_gagal(client, tok, mitra):
    client.post("/v1/royalti", json=royalti_body(), headers=tok("scm"))
    client.post("/v1/royalti", json=royalti_body(ref=f"ROY-{PERIODE}-LBL-099", pemasok_id="LBL-099"), headers=tok("scm"))
    client.post("/v1/penggajian", json=gaji_body(), headers=tok("hrm"))
    r = client.post("/ui/api/utang/royalti/bayar-semua").json
    assert r["dibayar"] == [f"ROY-{PERIODE}-LBL-001"]
    assert [g["id"] for g in r["gagal"]] == [f"ROY-{PERIODE}-LBL-099"]  # rekening pemasok tidak ada di SCM
    mitra.mati.add("hrm")
    g = client.post("/ui/api/utang/gaji/bayar-semua").json
    assert g["jumlah"] == 1 and g["panggilan_gagal"] == 1  # tersimpan, panggilan balik masuk antrean
    assert client.post("/ui/api/utang/ngawur/bayar-semua").status_code == 404
    for jenis in ("royalti", "gaji"):
        assert client.get(f"/ui/utang/{jenis}").status_code == 200


def test_log_409_bukan_ditolak(client, tok):
    client.post("/v1/invoice", json=invoice_body(), headers=tok("crm"))
    assert client.post("/v1/invoice", json=invoice_body(), headers=tok("crm")).status_code == 409
    lid = get_log_terakhir(client)
    h = client.get(f"/ui/log?id={lid}").get_data(as_text=True)
    assert "Sudah tercatat (anti dobel)" in h and "Keuangan menolak panggilan ini" not in h


def get_log_terakhir(client):
    import sqlite3
    conn = sqlite3.connect(client.application.config["DATABASE"])
    return conn.execute("SELECT MAX(id) FROM log_api WHERE status_code = 409").fetchone()[0]


# ------------------------------------------------------------------ PDF lewat API untuk sistem lain
def test_api_pdf_dokumen_sendiri(client, tok, mitra):
    client.post("/v1/invoice", json=invoice_body(), headers=tok("crm"))
    client.post("/v1/royalti", json=royalti_scm_body(), headers=tok("scm"))
    client.post("/v1/pembelian-lisensi", json=lisensi_body(), headers=tok("scm"))
    client.post("/v1/tagihan-vendor", json=vendor_body(), headers=tok("scm"))
    client.post("/v1/penggajian", json=gaji_body(rincian_pegawai=PEGAWAI), headers=tok("hrm"))
    client.post("/ui/api/invoice/INV-2026-0001/bayar")
    boleh = [("crm", "/v1/invoice/INV-2026-0001/pdf"), ("crm", f"/v1/invoice/SUB-0031-{PERIODE}/pdf"),
             ("scm", "/v1/royalti/ROY-0001/pdf"), ("scm", "/v1/pembelian-lisensi/BLI-0001/pdf"),
             ("scm", f"/v1/tagihan-vendor/CDN-{PERIODE}/pdf"), ("hrm", f"/v1/penggajian/GAJI-{PERIODE}/pdf"),
             ("demo", "/v1/invoice/INV-2026-0001/pdf")]
    for cid, url in boleh:
        r = client.get(url, headers=tok(cid))
        assert r.status_code == 200 and r.data[:5] == b"%PDF-", (cid, url, r.status_code)
        assert "attachment" in r.headers["Content-Disposition"]
    assert "inline" in client.get("/v1/invoice/INV-2026-0001/pdf?lihat=1", headers=tok("crm")).headers["Content-Disposition"]
    # hanya pemilik dokumen
    assert client.get("/v1/invoice/INV-2026-0001/pdf", headers=tok("scm")).status_code == 401
    assert client.get("/v1/royalti/ROY-0001/pdf", headers=tok("hrm")).status_code == 401
    assert client.get(f"/v1/penggajian/GAJI-{PERIODE}/pdf", headers=tok("scm")).status_code == 401
    assert client.get("/v1/invoice/INV-2026-0001/pdf").status_code == 401  # tanpa token
    # tidak ada / jenis salah
    assert client.get("/v1/invoice/INV-9999/pdf", headers=tok("crm")).json["error"]
    assert client.get("/v1/royalti/BLI-0001/pdf", headers=tok("scm")).status_code == 404
    # tercatat di log tanpa isi biner
    import sqlite3
    conn = sqlite3.connect(client.application.config["DATABASE"])
    resp = conn.execute("SELECT resp_body FROM log_api WHERE path LIKE '/v1/royalti/ROY-0001/pdf%'").fetchone()[0]
    assert '"file": "PDF"' in resp


def test_slip_gaji_pdf_untuk_gaji_saya(client, tok, mitra):
    client.post("/v1/penggajian", json=gaji_body(rincian_pegawai=PEGAWAI), headers=tok("hrm"))
    for cid in ("scm", "hrm"):
        r = client.get(f"/v1/gaji/pdf?id_pegawai=EMP-001&periode={PERIODE}", headers=tok(cid))
        assert r.status_code == 200 and r.data[:5] == b"%PDF-"
        assert f"slip-gaji-EMP-001-{PERIODE}.pdf" in r.headers["Content-Disposition"]
    assert client.get("/v1/gaji/pdf?id_pegawai=EMP-001", headers=tok("scm")).status_code == 200  # periode terbaru
    assert client.get("/v1/gaji/pdf?id_pegawai=EMP-001", headers=tok("crm")).status_code == 401
    assert client.get("/v1/gaji/pdf", headers=tok("scm")).status_code == 400
    assert client.get("/v1/gaji/pdf?id_pegawai=EMP-001&periode=2026-13", headers=tok("scm")).status_code == 400
    assert client.get("/v1/gaji/pdf?id_pegawai=EMP-999", headers=tok("scm")).status_code == 404
    client.post(f"/ui/api/utang/GAJI-{PERIODE}/bayar")
    assert client.get(f"/ui/pdf/slip-gaji?id_pegawai=EMP-002&periode={PERIODE}").mimetype == "application/pdf"
    assert "slip-gaji?id_pegawai=EMP-001" in client.get(f"/ui/utang/detail/GAJI-{PERIODE}").get_data(as_text=True)
