"""Tampilan web staf keuangan (/ui/...) dan aksi tombolnya (/ui/api/...).

Tombol tidak pernah memanggil sistem lain langsung dari browser: tombol memanggil server Keuangan,
lalu server yang memanggil CRM, SCM, atau HRM lewat klien_keluar.
"""
import calendar
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

from flask import Blueprint, abort, current_app, jsonify, redirect, render_template, request, url_for

from . import klien_keluar, laporan, layanan
from .db import get_db, reset_demo
from .jurnal import hari_ini
from .layanan import LayananError

bp = Blueprint("ui", __name__, url_prefix="/ui", template_folder="templates", static_folder="static")

JENIS_UTANG = {
    "royalti": {"judul": "Utang Royalti", "asal": "SCM", "pihak": "Pemasok", "tombol": "Bayar royalti"},
    "gaji": {"judul": "Utang Gaji", "asal": "HRM", "pihak": "Penerima", "tombol": "Bayar gaji"},
    "vendor": {"judul": "Utang Vendor", "asal": "SCM", "pihak": "Vendor", "tombol": "Bayar vendor"},
    "lisensi": {"judul": "Utang Lisensi", "asal": "SCM", "pihak": "Pemasok", "tombol": "Bayar lisensi"},
}


# ------------------------------------------------------------------ filter template
@bp.app_template_filter("rp")
def rp(n, kurung=True):
    if n is None:
        return "-"
    s = f"{abs(int(n)):,}".replace(",", ".")
    if n < 0:
        return f"(Rp{s})" if kurung else f"-Rp{s}"
    return f"Rp{s}"


@bp.app_template_filter("rp_singkat")
def rp_singkat(n):
    """1641993190 -> 'Rp1,64 M', 313006810 -> 'Rp313 jt', 86990 -> 'Rp87 rb'."""
    if n is None:
        return "-"
    a = abs(n)
    if a >= 1_000_000_000:
        s = f"{a / 1_000_000_000:.2f}".rstrip("0").rstrip(".") + " M"
    elif a >= 100_000_000:  # ratusan juta: tanpa desimal supaya muat di kartu
        s = f"{a / 1_000_000:.0f} jt"
    elif a >= 1_000_000:
        s = f"{a / 1_000_000:.1f}".rstrip("0").rstrip(".") + " jt"
    elif a >= 1_000:
        s = f"{a / 1_000:.0f} rb"
    else:
        s = str(a)
    return ("−" if n < 0 else "") + "Rp" + s.replace(".", ",")


@bp.app_template_filter("angka")
def angka(n):
    if n in (None, 0):
        return "" if n is None else "0"
    return f"{int(n):,}".replace(",", ".")


BULAN = ["Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des"]


@bp.app_template_filter("tgl")
def tgl(s):
    if not s:
        return "-"
    try:
        y, m, d = s[:10].split("-")
        return f"{int(d)} {BULAN[int(m) - 1]} {y}"
    except (ValueError, IndexError):
        return s


@bp.app_template_filter("periode_nama")
def periode_nama(p):
    nama = ["Januari", "Februari", "Maret", "April", "Mei", "Juni", "Juli", "Agustus", "September", "Oktober",
            "November", "Desember"]
    try:
        y, m = p.split("-")
        return f"{nama[int(m) - 1]} {y}"
    except (ValueError, IndexError, AttributeError):
        return p


@bp.app_template_filter("waktu_lalu")
def waktu_lalu(s):
    """'2026-12-06 11:35:24' -> 'baru saja' / '5 mnt' / '2 jam' / '3 hari'."""
    try:
        t = datetime.strptime(s[:19], "%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return s or ""
    detik = int((datetime.now() - t).total_seconds())
    if detik < 60:
        return "baru saja"
    if detik < 3600:
        return f"{detik // 60} mnt"
    if detik < 86400:
        return f"{detik // 3600} jam"
    return f"{detik // 86400} hari"


@bp.app_template_filter("json_rapi")
def json_rapi(s):
    """Tampilkan body log sebagai JSON berindentasi bila bisa, apa adanya bila tidak."""
    if not s:
        return ""
    try:
        return json.dumps(json.loads(s), ensure_ascii=False, indent=2)
    except (TypeError, ValueError):
        return s


@bp.app_template_filter("inisial")
def inisial(nama):
    kata = [k for k in (nama or "?").replace("(", " ").split() if k[:1].isalpha()]
    return "".join(k[0] for k in kata[:2]).upper() or "?"


@bp.app_context_processor
def _konteks():
    try:
        gagal = get_db().execute("SELECT COUNT(*) FROM panggilan_keluar WHERE status = 'gagal'").fetchone()[0]
    except Exception:  # halaman error tetap bisa dirender walau database bermasalah
        gagal = 0
    return {"PERIODE": current_app.config["PERIODE_DEMO"], "HARI_INI": hari_ini(), "JENIS_UTANG": JENIS_UTANG,
            "path": request.path, "JUMLAH_GAGAL": gagal}


def _periode():
    p = request.args.get("periode") or current_app.config["PERIODE_DEMO"]
    try:
        return layanan.cek_periode(p)
    except LayananError:
        return current_app.config["PERIODE_DEMO"]


# ------------------------------------------------------------------ halaman
ASAL_UTANG = {"royalti": "scm", "gaji": "hrm", "vendor": "scm", "lisensi": "scm"}


def _aktivitas_harian(db, per):
    """Jumlah jurnal per tanggal di periode, untuk grafik titik di ringkasan."""
    y, m = map(int, per.split("-"))
    hari = calendar.monthrange(y, m)[1]
    rows = {r["tanggal"]: r for r in db.execute(
        """SELECT j.tanggal, COUNT(DISTINCT j.jurnal_id) n, COALESCE(SUM(b.debit), 0) total
           FROM jurnal j JOIN jurnal_baris b ON b.jurnal_id = j.jurnal_id
           WHERE j.tanggal LIKE ? AND j.sumber_jenis <> 'saldo_awal' GROUP BY j.tanggal""", (per + "-%",))}
    out = []
    for d in range(1, hari + 1):
        t = f"{per}-{d:02d}"
        r = rows.get(t)
        out.append({"tanggal": t, "hari": d, "n": r["n"] if r else 0, "total": r["total"] if r else 0})
    return out


def _prioritas(db):
    def dua(q, *a):
        r = db.execute(q, a).fetchone()
        return (r[0] or 0, r[1] or 0)

    inv = dua("SELECT SUM(status = 'lunas'), COUNT(*) FROM invoice")
    tempo = db.execute("SELECT MIN(jatuh_tempo) FROM invoice WHERE status <> 'lunas'").fetchone()[0]
    out = [{"judul": "Tagihan pelanggan", "ket": "Invoice dari CRM yang perlu dilunasi.", "selesai": inv[0],
            "total": inv[1], "satuan": "lunas", "tanggal": tempo, "href": "/ui/invoice?status=belum_bayar"}]
    for jenis, judul, ket in [("royalti", "Royalti pemasok", "Bayar ke rekening pemasok dari SCM."),
                              ("gaji", "Penggajian", "Gaji karyawan dari HRM."),
                              ("lisensi", "Pembelian lisensi", "Biaya kontrak lisensi hasil negosiasi SCM."),
                              ("vendor", "Tagihan vendor", "Biaya CDN/cloud dari SCM.")]:
        s = dua("SELECT SUM(status = 'dibayar'), COUNT(*) FROM utang WHERE jenis = ?", jenis)
        out.append({"judul": judul, "ket": ket, "selesai": s[0], "total": s[1], "satuan": "dibayar",
                    "tanggal": None, "href": f"/ui/utang/{jenis}"})
    pk = dua("SELECT SUM(status = 'berhasil'), COUNT(*) FROM panggilan_keluar")
    out.append({"judul": "Panggilan balik", "ket": "Kirim ulang panggilan yang gagal.", "selesai": pk[0],
                "total": pk[1], "satuan": "terkirim", "tanggal": None, "href": "/ui/log"})
    return out


def _dokumen(db, tab):
    inv = [{"jenis": "Invoice", "asal": "crm", "id": r["invoice_id"], "pihak": r["nama_pelanggan"],
            "sub": r["pelanggan_id"], "ket": f"Langganan {r['paket_id']}", "tanggal": r["jatuh_tempo"],
            "jumlah": r["jumlah"], "status": r["status"], "masuk": True,
            "href": url_for("ui.detail_invoice", invoice_id=r["invoice_id"])}
           for r in db.execute("SELECT * FROM invoice ORDER BY invoice_id DESC")]
    ut = [{"jenis": JENIS_UTANG[r["jenis"]]["judul"], "asal": ASAL_UTANG[r["jenis"]], "id": r["utang_id"],
           "pihak": r["nama_pihak"], "sub": r["pihak_id"] if r["jenis"] in ("royalti", "lisensi") else r["periode"],
           "ket": r["keterangan"] or "", "tanggal": r["dibuat_pada"], "jumlah": r["jumlah"], "status": r["status"],
           "masuk": False, "href": url_for("ui.detail_utang", utang_id=r["utang_id"])}
          for r in db.execute("SELECT * FROM utang ORDER BY dibuat_pada DESC, utang_id DESC")]
    semua = inv + ut
    terbuka = [d for d in semua if d["status"] not in ("lunas", "dibayar")]
    kelompok = {"perlu": terbuka, "masuk": inv, "keluar": ut,
                "selesai": [d for d in semua if d["status"] in ("lunas", "dibayar")]}
    hitung = {k: len(v) for k, v in kelompok.items()}
    return kelompok.get(tab, terbuka)[:8], hitung


@bp.get("/")
def ringkasan():
    db = get_db()
    per = _periode()
    tab = request.args.get("tab", "perlu")
    dok, hitung = _dokumen(db, tab)
    hari = _aktivitas_harian(db, per)
    return render_template(
        "ringkasan.html", r=laporan.ringkasan(db, per), lr=laporan.laba_rugi(db, per), hari=hari,
        maks_hari=max([h["n"] for h in hari] + [4]), prioritas=_prioritas(db), dok=dok, hitung=hitung, tab=tab,
        saldo_awal=laporan.arus_kas(db, per)["saldo_awal"],
    )


@bp.get("/cari")
def cari():
    """Kotak cari di panel aksi cepat: lompat langsung ke invoice, utang, atau jurnal."""
    q = (request.args.get("q") or "").strip()
    db = get_db()
    if q:
        like = f"%{q}%"
        r = db.execute("SELECT invoice_id FROM invoice WHERE invoice_id LIKE ? OR nama_pelanggan LIKE ? "
                       "OR langganan_id LIKE ? ORDER BY invoice_id DESC", (like, like, like)).fetchone()
        if r:
            return redirect(url_for("ui.detail_invoice", invoice_id=r[0]))
        r = db.execute("SELECT utang_id FROM utang WHERE utang_id LIKE ? OR nama_pihak LIKE ? OR pihak_id LIKE ?",
                       (like, like, like)).fetchone()
        if r:
            return redirect(url_for("ui.detail_utang", utang_id=r[0]))
        if db.execute("SELECT 1 FROM jurnal WHERE jurnal_id LIKE ?", (like,)).fetchone():
            return redirect(url_for("ui.jurnal") + f"#{q.upper()}")
    return render_template("error.html", kode="Tidak ditemukan",
                           pesan=f"Tidak ada invoice, utang, atau jurnal yang cocok dengan “{q}”."), 404


@bp.get("/invoice")
def daftar_invoice():
    db = get_db()
    status = request.args.get("status", "")
    q, args = "SELECT * FROM invoice", []
    if status in ("belum_bayar", "lunas", "lewat_jatuh_tempo"):
        q += " WHERE status = ?"
        args.append(status)
    hitung = {r["status"]: r["n"] for r in db.execute("SELECT status, COUNT(*) n FROM invoice GROUP BY status")}
    total = db.execute("SELECT COALESCE(SUM(jumlah),0) FROM invoice WHERE status <> 'lunas'").fetchone()[0]
    return render_template("invoice.html", invoice=db.execute(q + " ORDER BY invoice_id DESC", args).fetchall(),
                           status=status, hitung=hitung, total_piutang=total)


def _jurnal_terkait(db, ids):
    ids = [i for i in ids if i]
    if not ids:
        return []
    tanda = ",".join("?" * len(ids))
    js = db.execute(f"SELECT * FROM jurnal WHERE sumber_id IN ({tanda}) ORDER BY jurnal_id", ids).fetchall()
    return [{"j": j, "baris": db.execute("SELECT b.*, a.nama FROM jurnal_baris b JOIN akun a ON a.kode = b.akun_kode "
                                         "WHERE jurnal_id = ? ORDER BY b.id", (j["jurnal_id"],)).fetchall()} for j in js]


@bp.get("/invoice/<invoice_id>")
def detail_invoice(invoice_id):
    db = get_db()
    inv = db.execute("SELECT * FROM invoice WHERE invoice_id = ?", (invoice_id,)).fetchone()
    if inv is None:
        abort(404)
    pay = db.execute("SELECT * FROM pembayaran WHERE dokumen_id = ?", (invoice_id,)).fetchone()
    antre = db.execute("SELECT * FROM panggilan_keluar WHERE path LIKE ? ORDER BY id DESC",
                       (f"%/langganan/{inv['langganan_id']}/%",)).fetchall()
    return render_template("invoice_detail.html", inv=inv, pay=pay, antre=antre,
                           jurnal=_jurnal_terkait(db, [invoice_id, pay["pembayaran_id"] if pay else None]))


@bp.get("/utang/<jenis>")
def daftar_utang(jenis):
    if jenis not in JENIS_UTANG:
        abort(404)
    db = get_db()
    rows = db.execute("SELECT * FROM utang WHERE jenis = ? ORDER BY dibuat_pada DESC, utang_id DESC", (jenis,)).fetchall()
    total = db.execute("SELECT COALESCE(SUM(jumlah),0) FROM utang WHERE jenis = ? AND status = 'menunggu_bayar'",
                       (jenis,)).fetchone()[0]
    return render_template("utang.html", jenis=jenis, info=JENIS_UTANG[jenis], utang=rows, total=total)


@bp.get("/utang/detail/<utang_id>")
def detail_utang(utang_id):
    db = get_db()
    u = db.execute("SELECT * FROM utang WHERE utang_id = ?", (utang_id,)).fetchone()
    if u is None:
        abort(404)
    pay = db.execute("SELECT * FROM pembayaran WHERE dokumen_id = ?", (utang_id,)).fetchone()
    rincian = db.execute("SELECT * FROM utang_rincian WHERE utang_id = ? ORDER BY id", (utang_id,)).fetchall()
    pegawai = db.execute("SELECT * FROM gaji_pegawai WHERE utang_id = ? ORDER BY divisi, id_pegawai", (utang_id,)).fetchall()
    antre = db.execute("SELECT * FROM panggilan_keluar WHERE path LIKE ? ORDER BY id DESC", (f"%/{utang_id}/%",)).fetchall()
    return render_template("utang_detail.html", u=u, info=JENIS_UTANG[u["jenis"]], pay=pay, rincian=rincian, pegawai=pegawai, antre=antre,
                           jurnal=_jurnal_terkait(db, [utang_id, pay["pembayaran_id"] if pay else None]))


@bp.get("/jurnal")
def jurnal():
    db = get_db()
    js = db.execute("SELECT * FROM jurnal ORDER BY jurnal_id DESC").fetchall()
    baris = {}
    for b in db.execute("SELECT b.*, a.nama FROM jurnal_baris b JOIN akun a ON a.kode = b.akun_kode ORDER BY b.id"):
        baris.setdefault(b["jurnal_id"], []).append(b)
    tot = db.execute("SELECT COALESCE(SUM(debit),0), COALESCE(SUM(kredit),0) FROM jurnal_baris").fetchone()
    return render_template("jurnal.html", jurnal=js, baris=baris, total_d=tot[0], total_k=tot[1],
                           akun=db.execute("SELECT * FROM akun ORDER BY kode").fetchall())


@bp.get("/buku-besar")
def buku_besar():
    db = get_db()
    akun = db.execute("SELECT * FROM akun ORDER BY kode").fetchall()
    kode = request.args.get("akun") or "1-101"
    bb = laporan.buku_besar(db, kode)
    if bb is None:
        abort(404)
    return render_template("buku_besar.html", akun=akun, bb=bb, kode=kode)


@bp.get("/laporan")
def halaman_laporan():
    db = get_db()
    per = _periode()
    tanggal = request.args.get("tanggal") or hari_ini()
    try:
        layanan.cek_tanggal(tanggal)
    except LayananError:
        tanggal = hari_ini()
    return render_template("laporan.html", periode=per, tanggal=tanggal, tab=request.args.get("tab", "laba-rugi"),
                           lr=laporan.laba_rugi(db, per), ns=laporan.neraca_saldo(db, per),
                           nr=laporan.neraca(db, per), ak=laporan.arus_kas(db, per),
                           up=laporan.umur_piutang(db, tanggal))


@bp.get("/log")
def log():
    db = get_db()
    filt = request.args.get("mitra", "")
    q, args = "SELECT * FROM log_api", []
    if filt in klien_keluar.NAMA:
        q += " WHERE mitra = ?"
        args.append(filt)
    rows = db.execute(q + " ORDER BY id DESC LIMIT 200", args).fetchall()
    pilih_id = request.args.get("id", type=int)
    pilih = next((r for r in rows if r["id"] == pilih_id), None) or (rows[0] if rows else None)
    if pilih_id and pilih and pilih["id"] != pilih_id:  # entri di luar 200 terakhir
        pilih = db.execute("SELECT * FROM log_api WHERE id = ?", (pilih_id,)).fetchone() or pilih
    return render_template(
        "log.html", pilih=pilih, filt=filt,
        log=rows,
        antre=db.execute("SELECT * FROM panggilan_keluar ORDER BY (status = 'gagal') DESC, id DESC LIMIT 100").fetchall(),
        mitra={k: v.get("base_url", "") for k, v in current_app.config["MITRA"].items()},
        config_file=current_app.config["CONFIG_FILE"])


@bp.get("/api-docs")
def api_docs():
    return render_template("api_docs.html")


# ------------------------------------------------------------------ aksi tombol (JSON)
def _aksi(fungsi):
    try:
        return jsonify(fungsi())
    except LayananError as e:
        return jsonify(e.body()), e.status


@bp.post("/api/invoice/<invoice_id>/bayar")
def aksi_bayar_invoice(invoice_id):
    return _aksi(lambda: layanan.bayar_invoice(get_db(), invoice_id))


def _bayar_semua(ids, bayar):
    """Bayar satu per satu supaya tiap dokumen punya pembayaran, jurnal, dan panggilan balik sendiri.
    Dokumen yang gagal (mis. rekening pemasok belum bisa diambil) dilewati dan dilaporkan."""
    db = get_db()
    dibayar, gagal, panggilan_gagal, total = [], [], 0, 0
    for doc_id, jumlah in ids:
        try:
            h = bayar(db, doc_id)
        except LayananError as e:
            if e.status != 409:  # 409 = sudah dibayar di tab lain, bukan kegagalan
                gagal.append({"id": doc_id, "error": e.body().get("error")})
            continue
        dibayar.append(doc_id)
        total += jumlah
        if h.get("panggilan") and not h["panggilan"].get("ok"):
            panggilan_gagal += 1
    return {"dibayar": dibayar, "jumlah": len(dibayar), "total": total, "gagal": gagal,
            "panggilan_gagal": panggilan_gagal}


@bp.post("/api/invoice/bayar-semua")
def aksi_bayar_semua_invoice():
    rows = get_db().execute("SELECT invoice_id, jumlah FROM invoice WHERE status IN ('belum_bayar', 'lewat_jatuh_tempo') "
                            "ORDER BY invoice_id").fetchall()
    return jsonify(_bayar_semua([(r[0], r[1]) for r in rows], layanan.bayar_invoice))


@bp.post("/api/utang/<jenis>/bayar-semua")
def aksi_bayar_semua_utang(jenis):
    if jenis not in JENIS_UTANG:
        return jsonify({"error": f"jenis utang {jenis} tidak dikenal"}), 404
    rows = get_db().execute("SELECT utang_id, jumlah FROM utang WHERE jenis = ? AND status = 'menunggu_bayar' "
                            "ORDER BY dibuat_pada, utang_id", (jenis,)).fetchall()
    return jsonify(_bayar_semua([(r[0], r[1]) for r in rows], layanan.bayar_utang))


@bp.post("/api/jatuh-tempo")
def aksi_jatuh_tempo():
    data = request.get_json(silent=True) or {}
    return _aksi(lambda: layanan.cek_jatuh_tempo(get_db(), data.get("tanggal") or None))


@bp.get("/api/utang/<utang_id>/rekening")
def aksi_rekening(utang_id):
    db = get_db()
    u = db.execute("SELECT * FROM utang WHERE utang_id = ?", (utang_id,)).fetchone()
    if u is None:
        return jsonify({"error": "utang tidak ditemukan"}), 404
    if u["rekening_tujuan"] and not request.args.get("segar"):
        return jsonify({"rekening": u["rekening_tujuan"], "sumber": "tagihan SCM"})
    rek, err = layanan.ambil_rekening(db, u)
    if rek is None:
        return jsonify({"error": err}), 502
    db.execute("UPDATE utang SET rekening_tujuan = ? WHERE utang_id = ?", (rek, utang_id))
    return jsonify({"rekening": rek, "sumber": "GET /v1/pemasok"})


@bp.post("/api/utang/<utang_id>/bayar")
def aksi_bayar_utang(utang_id):
    return _aksi(lambda: layanan.bayar_utang(get_db(), utang_id))


@bp.post("/api/kirim-ulang/<int:antrean_id>")
def aksi_kirim_ulang(antrean_id):
    h = klien_keluar.kirim_ulang(get_db(), antrean_id)
    if h is None:
        return jsonify({"error": "panggilan tidak ditemukan"}), 404
    return jsonify(h.ringkas())


@bp.post("/api/reset")
def aksi_reset():
    reset_demo(get_db())
    klien_keluar.lupakan_token()
    return jsonify({"status": "ok"})


@bp.get("/api/koneksi")
def aksi_koneksi():
    mitra = list(klien_keluar.NAMA)
    app = current_app._get_current_object()  # thread pekerja tidak punya app context sendiri
    with ThreadPoolExecutor(max_workers=3) as ex:
        hasil = list(ex.map(lambda m: _health(app, m), mitra))
    return jsonify(hasil)


def _health(app, m):
    with app.app_context():
        return klien_keluar.cek_health(m)


@bp.get("/api/log")
def aksi_log():
    setelah = request.args.get("setelah", 0, type=int)
    rows = get_db().execute("SELECT * FROM log_api WHERE id > ? ORDER BY id DESC LIMIT 100", (setelah,)).fetchall()
    gagal = get_db().execute("SELECT COUNT(*) FROM panggilan_keluar WHERE status = 'gagal'").fetchone()[0]
    return jsonify({"log": [dict(r) for r in rows], "gagal": gagal})
