"""Server tiruan (mock) CRM, SCM, atau HRM untuk menguji Keuangan tanpa menunggu kelompok lain.

Satu proses = satu peran. Jalankan tiga terminal:
    python mock/mock_mitra.py --peran crm     (port 5101)
    python mock/mock_mitra.py --peran scm     (port 5102)
    python mock/mock_mitra.py --peran hrm     (port 5103)

Buka http://127.0.0.1:5101/ untuk tombol pengirim transaksi ke Keuangan (invoice, royalti, gaji, vendor)
dan tombol "Matikan" untuk mensimulasikan server mitra mati (menguji Kirim ulang).

Data mengikuti Data Demo/seed (pemasok, harga paket, gaji Desember Rp312.180.000).

Peran SCM meniru repo SCM asli (github.com/nettaaass/scm_spotify-2):
- tidak ada /oauth/token; login memakai token tetap (Bearer / X-API-Key),
- respons dibungkus {"status": "sukses", "pesan", "data"},
- tagihan dikirim dengan payload build_finance_payload() dan build_license_purchase_payload().
"""
import argparse
import json
import secrets
import time
from pathlib import Path

import requests
from flask import Flask, jsonify, redirect, render_template_string, request

PORT = {"crm": 5101, "scm": 5102, "hrm": 5103}
WARNA = {"crm": "#2563eb", "scm": "#9333ea", "hrm": "#ea580c"}
SECRET_KEUANGAN = "dev-secret-keuangan"  # secret client 'keuangan' di mock ini

PEMASOK = {
    "LBL-001": ("Nada Records", "1100000001"),
    "LBL-002": ("Suara Nusantara", "1100000002"),
    "LBL-003": ("Kolektif Indie", "1100000003"),
    "LBL-004": ("Global Sound Dist.", "1100000004"),
    "LBL-005": ("Ruang Kreator", "1100000005"),
}
GAJI_DIVISI = {"ENG": 108900000, "KUR": 35750000, "LIS": 44550000, "SUP": 34430000, "MKT": 29700000,
               "FIN": 31350000, "HR": 27500000}
_SEED_HRM = Path(__file__).resolve().parent.parent / "Data Demo" / "seed" / "hrm.json"
KARYAWAN = json.loads(_SEED_HRM.read_text(encoding="utf-8"))["karyawan"] if _SEED_HRM.exists() else []


def _pemasok_scm(pid):
    nama, rek = PEMASOK[pid]
    return {"id_pemasok": pid, "nama": nama, "alamat": "Jakarta", "email": f"finance@{pid.lower()}.contoh.id",
            "rekening": {"bank": "Bank Simulasi", "nomor_rekening": rek, "atas_nama": f"PT {nama}"}}


def _royalti_scm(rid, pid, periode, lagu, judul, putar, tarif):
    """Sama dengan build_finance_payload() di SCM: satu lagu per tagihan, angka float."""
    return {"sumber": "SCM", "id_royalti": rid, "periode": periode, "pemasok": _pemasok_scm(pid),
            "rincian": {"id_lagu": lagu, "judul_lagu": judul, "artis": "Artis Simulasi", "negara": "ID",
                        "id_kontrak": "LIC-001", "jumlah_pemutaran": putar, "tarif_per_pemutaran": float(tarif),
                        "rumus": f"{putar} x {tarif} = {putar * tarif}"},
            "total_royalti": float(putar * tarif), "mata_uang": "IDR",
            "tanggal_pengajuan": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "callback_status_url": f"http://127.0.0.1:5102/v1/royalti/{rid}/status"}


def buat_app(peran, keuangan_url, secret_ke_keuangan, periode):
    app = Flask(f"mock_{peran}")
    st = {"mati": False, "token": {}, "masuk": [], "kirim": [], "token_keuangan": None, "urut": 40}

    # ---------------------------------------------------------- sisi server (dipanggil Keuangan)
    @app.before_request
    def _mati():
        if st["mati"] and (request.path.startswith("/v1") or request.path == "/oauth/token"):
            return jsonify({"error": f"{peran.upper()} sedang mati (simulasi)"}), 503

    def catat(status, body):
        isi = request.get_json(silent=True)
        if isinstance(isi, dict) and "client_secret" in isi:
            isi = {**isi, "client_secret": "***"}  # secret tidak ditampilkan di halaman mock
        st["masuk"].insert(0, {"waktu": time.strftime("%H:%M:%S"), "metode": request.method, "path": request.path,
                               "body": isi, "status": status, "resp": body})
        return jsonify(body), status

    @app.post("/oauth/token")
    def token():
        d = request.get_json(silent=True) or {}
        if d.get("client_id") != "keuangan" or d.get("client_secret") != SECRET_KEUANGAN:
            return catat(401, {"error": "client_id atau client_secret salah"})
        t = secrets.token_urlsafe(16)
        st["token"][t] = time.time() + 900
        return catat(200, {"access_token": t, "token_type": "Bearer", "expires_in": 900})

    def cek_token():
        t = request.headers.get("Authorization", "")[7:] or request.headers.get("X-API-Key", "")
        if peran == "scm":  # SCM asli hanya mengenal token tetap SCM_API_TOKEN
            return t == SECRET_KEUANGAN
        return st["token"].get(t, 0) > time.time()

    def ok_scm(data, pesan="Berhasil"):
        return catat(200, {"status": "sukses", "pesan": pesan, "data": data})

    @app.get("/v1/health")
    def health():
        return jsonify({"status": "ok", "sistem": f"{peran} (mock)"})

    if peran == "crm":
        @app.put("/v1/langganan/<lid>/status")
        def status_langganan(lid):
            if not cek_token():
                return catat(401, {"error": "token tidak sah"})
            d = request.get_json(silent=True) or {}
            if d.get("status") not in ("aktif", "ditangguhkan", "menunggu_bayar", "berhenti"):
                return catat(400, {"error": "status tidak dikenal"})
            return catat(200, {"langganan_id": lid, "status": d["status"]})

        @app.get("/v1/pelanggan/<pid>")
        def pelanggan(pid):
            if not cek_token():
                return catat(401, {"error": "token tidak sah"})
            return catat(200, {"pelanggan_id": pid, "nama": "Rina Ayu", "email": "rina.ayu@contoh.id", "kota": "Surabaya"})

    if peran == "scm":
        @app.get("/v1/pemasok/<pid>")
        def pemasok(pid):
            if not cek_token():
                return catat(401, {"error": "token tidak sah"})
            if pid not in PEMASOK:
                return catat(404, {"status": "gagal", "pesan": f"Pemasok {pid} tidak ditemukan"})
            return ok_scm({**_pemasok_scm(pid), "status": "aktif"})

        def status_bayar(kunci, rid, label):
            if not cek_token():
                return catat(401, {"status": "gagal", "pesan": "Token API tidak valid atau tidak dikirim"})
            d = request.get_json(silent=True) or {}
            if d.get("status") not in ("dibayar", "lunas", "diproses", "ditolak"):
                return catat(422, {"status": "gagal", "pesan": "Field 'status' wajib salah satu dari: diproses, dibayar, ditolak"})
            return ok_scm({kunci: rid, "status_pembayaran": "dibayar" if d["status"] == "lunas" else d["status"],
                           "referensi_pembayaran": d.get("referensi_pembayaran"), "tanggal_bayar": d.get("tanggal_bayar")},
                          f"Status pembayaran {label} diperbarui")

        @app.put("/v1/royalti/<rid>/status")
        def status_royalti(rid):
            return status_bayar("id_royalti", rid, "royalti")

        @app.put("/v1/pembelian-lisensi/<pid>/status")
        def status_lisensi(pid):
            return status_bayar("id_pembelian", pid, "pembelian lisensi")

    if peran == "hrm":
        @app.put("/v1/penggajian/<gid>/status")
        def status_gaji(gid):
            if not cek_token():
                return catat(401, {"error": "token tidak sah"})
            return catat(200, {"penggajian_id": gid, "status": (request.get_json(silent=True) or {}).get("status")})

    # ---------------------------------------------------------- sisi client (memanggil Keuangan)
    def ke_keuangan(path, body, metode="POST"):
        h = {"ngrok-skip-browser-warning": "true"}
        try:
            if peran == "scm":  # seperti SCM asli: token tetap KEUANGAN_API_TOKEN, tanpa minta token
                st["token_keuangan"] = (secret_ke_keuangan, float("inf"))
            if not st["token_keuangan"] or st["token_keuangan"][1] < time.time():
                r = requests.post(f"{keuangan_url}/oauth/token", json={"client_id": peran, "client_secret": secret_ke_keuangan},
                                  headers=h, timeout=5)
                if r.status_code != 200:
                    hasil = (r.status_code, r.json())
                    st["kirim"].insert(0, {"waktu": time.strftime("%H:%M:%S"), "path": "/oauth/token", "status": hasil[0], "resp": hasil[1], "body": None})
                    return
                st["token_keuangan"] = (r.json()["access_token"], time.time() + 850)
            r = requests.request(metode, f"{keuangan_url}{path}", json=body, timeout=5,
                                 headers={**h, "Authorization": f"Bearer {st['token_keuangan'][0]}"})
            try:
                resp = r.json()
            except ValueError:
                resp = r.text[:300]
            st["kirim"].insert(0, {"waktu": time.strftime("%H:%M:%S"), "metode": metode, "path": path, "status": r.status_code, "resp": resp, "body": body})
        except requests.RequestException as e:
            st["kirim"].insert(0, {"waktu": time.strftime("%H:%M:%S"), "metode": metode, "path": path, "status": "ERR", "resp": str(e), "body": body})

    AKSI = {}
    if peran == "crm":
        AKSI["invoice-rina"] = ("Kirim invoice Rina Ayu (Premium Family)", lambda: ke_keuangan("/v1/invoice", {
            "ref": f"SUB-0031-{periode}", "langganan_id": "SUB-0031", "pelanggan_id": "CUST-0031",
            "nama_pelanggan": "Rina Ayu", "paket_id": "PLAN-FAM", "periode": periode, "jumlah": 86990,
            "jatuh_tempo": f"{periode}-07"}))
        AKSI["invoice-telat"] = ("Kirim invoice yang sudah lewat jatuh tempo", lambda: (st.__setitem__("urut", st["urut"] + 1), ke_keuangan("/v1/invoice", {
            "ref": f"SUB-{st['urut']:04d}-{periode}", "langganan_id": f"SUB-{st['urut']:04d}", "pelanggan_id": f"CUST-{st['urut']:04d}",
            "nama_pelanggan": f"Pelanggan Simulasi {st['urut']}", "paket_id": "PLAN-IND", "periode": periode, "jumlah": 54990,
            "jatuh_tempo": f"{periode}-01"})))
        AKSI["invoice-salah"] = ("Kirim invoice dengan data salah (400)", lambda: ke_keuangan("/v1/invoice", {
            "ref": "SUB-9999-X", "langganan_id": "SUB-9999", "pelanggan_id": "CUST-9999", "nama_pelanggan": "Uji",
            "paket_id": "PLAN-IND", "periode": "Desember", "jumlah": -5, "jatuh_tempo": "besok"}))
    if peran == "scm":
        AKSI["royalti-1"] = ("Kirim royalti Nada Records (Rp913.800)", lambda: ke_keuangan(
            "/v1/royalti", _royalti_scm("ROY-0001", "LBL-001", periode, "TRK-0001", "Senja di Kota", 15230, 60)))
        AKSI["royalti-2"] = ("Kirim royalti Suara Nusantara (Rp420.500)", lambda: ke_keuangan(
            "/v1/royalti", _royalti_scm("ROY-0002", "LBL-002", periode, "TRK-0005", "Langit Jingga", 8410, 50)))
        AKSI["lisensi"] = ("Kirim pembelian lisensi Kolektif Indie (Rp15.000.000)", lambda: ke_keuangan("/v1/pembelian-lisensi", {
            "sumber": "SCM", "jenis": "pembelian_lisensi", "id_pembelian": "BLI-0001", "id_negosiasi": "NEG-0002",
            "pemasok": _pemasok_scm("LBL-003"),
            "kontrak": {"id_kontrak": "LIC-008", "tanggal_mulai": f"{periode}-24", "tanggal_berakhir": f"{int(periode[:4]) + 1}{periode[4:]}-24",
                        "wilayah": ["ID", "MY"], "tarif_royalti": 58.0},
            "nominal": 15000000.0, "mata_uang": "IDR", "tanggal_pengajuan": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "callback_status_url": "http://127.0.0.1:5102/v1/pembelian-lisensi/BLI-0001/status"}))
        AKSI["royalti-format-lama"] = ("Kirim royalti format lama tanpa rekening (Keuangan ambil rekening)", lambda: ke_keuangan("/v1/royalti", {
            "ref": f"ROY-{periode}-LBL-004", "periode": periode, "pemasok_id": "LBL-004", "nama_pemasok": "Global Sound Dist.",
            "jumlah": 630500, "rincian": [
                {"konten_id": "TRK-0005", "judul": "Langit Jingga", "jumlah_putar": 8410, "tarif": 50, "subtotal": 420500},
                {"konten_id": "TRK-0006", "judul": "Kopi Pagi", "jumlah_putar": 4200, "tarif": 50, "subtotal": 210000}]}))
        AKSI["royalti-x"] = ("Kirim royalti pemasok tak dikenal SCM (bayar gagal)", lambda: ke_keuangan("/v1/royalti", {
            "ref": f"ROY-{periode}-LBL-099", "periode": periode, "pemasok_id": "LBL-099", "nama_pemasok": "Pemasok Hilang",
            "jumlah": 10000, "rincian": [{"konten_id": "TRK-0099", "jumlah_putar": 200, "tarif": 50, "subtotal": 10000}]}))
        AKSI["cek-gaji"] = ("Cek gaji pegawai EMP-002 (GET /v1/gaji)", lambda: ke_keuangan("/v1/gaji?id_pegawai=EMP-002", None, "GET"))
        AKSI["vendor"] = ("Kirim tagihan CDN (Rp45.000.000)", lambda: ke_keuangan("/v1/tagihan-vendor", {
            "ref": f"CDN-{periode}", "vendor": "CDN Simulasi", "periode": periode, "jumlah": 45000000}))
    if peran == "hrm":
        AKSI["gaji"] = ("Kirim penggajian Desember (Rp312.180.000)", lambda: ke_keuangan("/v1/penggajian", {
            "ref": f"GAJI-{periode}", "periode": periode, "jumlah_karyawan": 22, "jumlah": sum(GAJI_DIVISI.values()),
            "rincian_divisi": [{"divisi": k, "jumlah": v} for k, v in GAJI_DIVISI.items()],
            "rincian_pegawai": [{"id_pegawai": k["karyawan_id"], "nama": k["nama"], "divisi": k["divisi_id"],
                                 "gaji_pokok": k["gaji_pokok"], "tunjangan": k["tunjangan"], "potongan": 0,
                                 "total": k["gaji_pokok"] + k["tunjangan"]} for k in KARYAWAN] or None}))

    @app.post("/mock/aksi/<kode>")
    def aksi(kode):
        if kode in AKSI:
            AKSI[kode][1]()
        return redirect("/")

    @app.post("/mock/mati")
    def toggle():
        st["mati"] = not st["mati"]
        return redirect("/")

    @app.post("/mock/bersihkan")
    def bersihkan():
        st["masuk"].clear()
        st["kirim"].clear()
        return redirect("/")

    @app.get("/")
    def halaman():
        return render_template_string(HALAMAN, peran=peran, warna=WARNA[peran], st=st, aksi=AKSI,
                                      keuangan=keuangan_url, j=lambda x: json.dumps(x, ensure_ascii=False, indent=1))

    return app


HALAMAN = """<!doctype html><html lang="id"><head><meta charset="utf-8"><title>Mock {{ peran|upper }}</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
body{font:14px/1.5 -apple-system,Segoe UI,sans-serif;margin:0;background:#f5f6f8;color:#111827}
header{background:{{ warna }};color:#fff;padding:14px 24px;display:flex;align-items:center;gap:12px}
header h1{margin:0;font-size:17px} header .s{opacity:.85;font-size:13px}
main{padding:20px 24px;display:grid;grid-template-columns:340px 1fr;gap:16px;max-width:1300px}
.card{background:#fff;border:1px solid #e5e7eb;border-radius:10px;padding:14px}
h2{font-size:14px;margin:0 0 10px} button{font:inherit;width:100%;text-align:left;padding:8px 10px;margin:0 0 6px;border:1px solid #e5e7eb;border-radius:7px;background:#fff;cursor:pointer}
button:hover{background:#f3f4f6} .mati{background:#fef2f2;border-color:#fecaca;color:#b91c1c}
table{width:100%;border-collapse:collapse;font-size:12.5px} td,th{padding:6px 8px;border-bottom:1px solid #f0f1f3;text-align:left;vertical-align:top}
pre{margin:0;white-space:pre-wrap;font:11.5px ui-monospace,Menlo,monospace;max-height:140px;overflow:auto}
.sc{font-weight:700} .s2{color:#15803d} .s4{color:#b45309} .s5,.sE{color:#b91c1c}
</style></head><body>
<header><h1>Mock {{ peran|upper }}</h1><span class="s">server tiruan untuk menguji Keuangan · Keuangan: {{ keuangan }}</span>
<span style="flex:1"></span><b>{{ 'MATI (simulasi)' if st.mati else 'HIDUP' }}</b></header>
<main>
<div>
  <div class="card"><h2>Kirim ke Keuangan</h2>
    {% for k, a in aksi.items() %}<form method="post" action="/mock/aksi/{{ k }}"><button>{{ a[0] }}</button></form>{% else %}<p>Peran ini tidak mengirim transaksi.</p>{% endfor %}
  </div>
  <div class="card" style="margin-top:12px"><h2>Simulasi gangguan</h2>
    <form method="post" action="/mock/mati"><button class="{{ 'mati' if not st.mati }}">{{ 'Hidupkan lagi' if st.mati else 'Matikan server ini (semua /v1 balas 503)' }}</button></form>
    <form method="post" action="/mock/bersihkan"><button>Bersihkan riwayat</button></form>
  </div>
</div>
<div>
  <div class="card"><h2>Panggilan dari Keuangan ke {{ peran|upper }}</h2>
    <table><tr><th>Waktu</th><th>Panggilan</th><th>Body</th><th>Status</th></tr>
    {% for m in st.masuk[:30] %}<tr><td>{{ m.waktu }}</td><td><code>{{ m.metode }} {{ m.path }}</code></td><td><pre>{{ j(m.body) }}</pre></td><td class="sc s{{ (m.status|string)[0] }}">{{ m.status }}</td></tr>
    {% else %}<tr><td colspan="4" style="color:#6b7280">Belum ada.</td></tr>{% endfor %}</table>
  </div>
  <div class="card" style="margin-top:12px"><h2>Kiriman {{ peran|upper }} ke Keuangan</h2>
    <table><tr><th>Waktu</th><th>Endpoint</th><th>Respons Keuangan</th><th>Status</th></tr>
    {% for m in st.kirim[:30] %}<tr><td>{{ m.waktu }}</td><td><code>{{ m.metode or 'POST' }} {{ m.path }}</code></td><td><pre>{{ j(m.resp) }}</pre></td><td class="sc s{{ (m.status|string)[0] }}">{{ m.status }}</td></tr>
    {% else %}<tr><td colspan="4" style="color:#6b7280">Belum ada.</td></tr>{% endfor %}</table>
  </div>
</div>
</main></body></html>"""


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--peran", choices=list(PORT), required=True)
    ap.add_argument("--port", type=int)
    ap.add_argument("--keuangan", default="http://127.0.0.1:5100", help="alamat server Keuangan")
    ap.add_argument("--secret", help="secret client <peran> di server Keuangan (default dev-secret-<peran>)")
    ap.add_argument("--periode", default="2026-12")
    a = ap.parse_args()
    port = a.port or PORT[a.peran]
    print(f"Mock {a.peran.upper()}: http://127.0.0.1:{port}/")
    buat_app(a.peran, a.keuangan.rstrip("/"), a.secret or f"dev-secret-{a.peran}", a.periode).run(port=port, threaded=True)
