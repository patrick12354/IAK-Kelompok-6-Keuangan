"""Laporan keuangan. Semua angka dihitung dari jurnal_baris, tidak ada angka yang disimpan dua kali."""
from datetime import date

BEBAN_KEY = {"5-101": "royalti", "5-102": "gaji", "5-103": "cdn", "5-104": "lisensi"}
KAS = "1-101"


def _akun(conn):
    return [dict(r) for r in conn.execute("SELECT * FROM akun ORDER BY kode")]


def _mutasi(conn, kondisi, args):
    """{kode: (debit, kredit)} dari jurnal yang memenuhi kondisi."""
    rows = conn.execute(f"""SELECT b.akun_kode, COALESCE(SUM(b.debit),0) d, COALESCE(SUM(b.kredit),0) k
                            FROM jurnal_baris b JOIN jurnal j ON j.jurnal_id = b.jurnal_id
                            WHERE {kondisi} GROUP BY b.akun_kode""", args).fetchall()
    return {r["akun_kode"]: (r["d"], r["k"]) for r in rows}


def _saldo(akun, d, k):
    """Saldo menurut saldo normal akun (positif = sesuai saldo normal)."""
    return d - k if akun["saldo_normal"] == "debit" else k - d


def laba_rugi(conn, periode):
    m = _mutasi(conn, "j.periode = ?", (periode,))
    pendapatan, beban, rincian = 0, {"royalti": 0, "gaji": 0, "cdn": 0, "lisensi": 0}, []
    for a in _akun(conn):
        if a["jenis"] not in ("pendapatan", "beban"):
            continue
        d, k = m.get(a["kode"], (0, 0))
        s = _saldo(a, d, k)
        rincian.append({"kode": a["kode"], "nama": a["nama"], "jenis": a["jenis"], "jumlah": s})
        if a["jenis"] == "pendapatan":
            pendapatan += s
        else:
            beban[BEBAN_KEY.get(a["kode"], a["kode"])] = beban.get(BEBAN_KEY.get(a["kode"], a["kode"]), 0) + s
    total_beban = sum(beban.values())
    return {"periode": periode, "pendapatan": pendapatan, "beban": beban, "total_beban": total_beban,
            "laba_rugi": pendapatan - total_beban, "rincian": rincian}


def neraca_saldo(conn, periode):
    m = _mutasi(conn, "j.periode <= ?", (periode,))
    baris, td, tk = [], 0, 0
    for a in _akun(conn):
        d, k = m.get(a["kode"], (0, 0))
        net = d - k
        debit, kredit = (net, 0) if net > 0 else (0, -net)
        if net == 0:  # tampil di kolom sesuai saldo normal
            debit, kredit = 0, 0
        td += debit
        tk += kredit
        baris.append({"kode": a["kode"], "nama": a["nama"], "jenis": a["jenis"], "saldo_normal": a["saldo_normal"],
                      "debit": debit, "kredit": kredit})
    return {"periode": periode, "akun": baris, "total_debit": td, "total_kredit": tk, "seimbang": td == tk}


def neraca(conn, periode):
    m = _mutasi(conn, "j.periode <= ?", (periode,))
    kel = {"aset": [], "kewajiban": [], "ekuitas": []}
    laba = 0
    for a in _akun(conn):
        d, k = m.get(a["kode"], (0, 0))
        s = _saldo(a, d, k)
        if a["jenis"] in kel:
            kel[a["jenis"]].append({"kode": a["kode"], "nama": a["nama"], "jumlah": s})
        elif a["jenis"] == "pendapatan":
            laba += s
        else:
            laba -= s
    kel["ekuitas"].append({"kode": "-", "nama": "Laba (rugi) berjalan", "jumlah": laba})
    ta = sum(x["jumlah"] for x in kel["aset"])
    tkw = sum(x["jumlah"] for x in kel["kewajiban"])
    te = sum(x["jumlah"] for x in kel["ekuitas"])
    return {"periode": periode, "aset": kel["aset"], "kewajiban": kel["kewajiban"], "ekuitas": kel["ekuitas"],
            "total_aset": ta, "total_kewajiban": tkw, "total_ekuitas": te,
            "total_kewajiban_ekuitas": tkw + te, "seimbang": ta == tkw + te}


SUMBER_KAS = {
    "invoice": ("masuk", "Penerimaan dari pelanggan"),
    "royalti": ("keluar", "Pembayaran royalti ke pemasok"),
    "gaji": ("keluar", "Pembayaran gaji karyawan"),
    "vendor": ("keluar", "Pembayaran vendor CDN/cloud"),
    "lisensi": ("keluar", "Pembayaran lisensi ke pemasok"),
}


def arus_kas(conn, periode):
    """Metode langsung. Saldo awal = kas sebelum periode + jurnal saldo awal di periode ini."""
    awal = conn.execute("""SELECT COALESCE(SUM(b.debit - b.kredit),0) FROM jurnal_baris b
                           JOIN jurnal j ON j.jurnal_id = b.jurnal_id
                           WHERE b.akun_kode = ? AND (j.periode < ? OR (j.periode = ? AND j.sumber_jenis = 'saldo_awal'))""",
                        (KAS, periode, periode)).fetchone()[0]
    rows = conn.execute("""SELECT b.debit, b.kredit, j.sumber_jenis, p.dokumen_jenis
                           FROM jurnal_baris b JOIN jurnal j ON j.jurnal_id = b.jurnal_id
                           LEFT JOIN pembayaran p ON p.pembayaran_id = j.sumber_id AND j.sumber_jenis = 'pembayaran'
                           WHERE b.akun_kode = ? AND j.periode = ? AND j.sumber_jenis <> 'saldo_awal'""",
                        (KAS, periode)).fetchall()
    pos = {}
    for r in rows:
        arah, nama = SUMBER_KAS.get(r["dokumen_jenis"], ("masuk" if r["debit"] else "keluar", "Lain-lain"))
        pos.setdefault((arah, nama), 0)
        pos[(arah, nama)] += r["debit"] - r["kredit"]
    masuk = [{"nama": n, "jumlah": v} for (a, n), v in pos.items() if a == "masuk"]
    keluar = [{"nama": n, "jumlah": -v} for (a, n), v in pos.items() if a == "keluar"]
    tm = sum(x["jumlah"] for x in masuk)
    tk = sum(x["jumlah"] for x in keluar)
    akhir = awal + tm - tk
    kas_buku = conn.execute("""SELECT COALESCE(SUM(b.debit - b.kredit),0) FROM jurnal_baris b
                               JOIN jurnal j ON j.jurnal_id = b.jurnal_id WHERE b.akun_kode = ? AND j.periode <= ?""",
                            (KAS, periode)).fetchone()[0]
    return {"periode": periode, "saldo_awal": awal, "masuk": masuk, "keluar": keluar, "total_masuk": tm,
            "total_keluar": tk, "kenaikan_bersih": tm - tk, "saldo_akhir": akhir, "cocok_dengan_buku_besar": akhir == kas_buku}


KELOMPOK_UMUR = ["Belum jatuh tempo", "1-30 hari", "31-60 hari", "Lebih dari 60 hari"]


def umur_piutang(conn, tanggal):
    acuan = date.fromisoformat(tanggal)
    kel = {n: {"nama": n, "banyak": 0, "jumlah": 0, "invoice": []} for n in KELOMPOK_UMUR}
    rows = conn.execute("SELECT invoice_id, langganan_id, nama_pelanggan, paket_id, jumlah, jatuh_tempo, status "
                        "FROM invoice WHERE status IN ('belum_bayar','lewat_jatuh_tempo') ORDER BY jatuh_tempo, invoice_id")
    for r in rows:
        hari = (acuan - date.fromisoformat(r["jatuh_tempo"])).days
        n = KELOMPOK_UMUR[0] if hari <= 0 else KELOMPOK_UMUR[1] if hari <= 30 else KELOMPOK_UMUR[2] if hari <= 60 else KELOMPOK_UMUR[3]
        kel[n]["banyak"] += 1
        kel[n]["jumlah"] += r["jumlah"]
        kel[n]["invoice"].append({**dict(r), "hari_terlambat": max(hari, 0)})
    daftar = list(kel.values())
    return {"tanggal": tanggal, "kelompok": daftar, "total": sum(k["jumlah"] for k in daftar),
            "banyak": sum(k["banyak"] for k in daftar)}


def buku_besar(conn, kode, periode=None):
    a = conn.execute("SELECT * FROM akun WHERE kode = ?", (kode,)).fetchone()
    if a is None:
        return None
    a = dict(a)
    q = """SELECT j.jurnal_id, j.tanggal, j.periode, j.keterangan, b.debit, b.kredit
           FROM jurnal_baris b JOIN jurnal j ON j.jurnal_id = b.jurnal_id WHERE b.akun_kode = ?"""
    args = [kode]
    if periode:
        q += " AND j.periode <= ?"
        args.append(periode)
    q += " ORDER BY j.jurnal_id, b.id"
    saldo, baris = 0, []
    for r in conn.execute(q, args):
        saldo += _saldo(a, r["debit"], r["kredit"])
        baris.append({**dict(r), "saldo": saldo})
    return {"akun": a, "baris": baris, "saldo_akhir": saldo,
            "total_debit": sum(b["debit"] for b in baris), "total_kredit": sum(b["kredit"] for b in baris)}


def ringkasan(conn, periode):
    m = _mutasi(conn, "j.periode <= ?", (periode,))
    akun = {a["kode"]: a for a in _akun(conn)}

    def s(kode):
        d, k = m.get(kode, (0, 0))
        return _saldo(akun[kode], d, k) if kode in akun else 0

    lr = laba_rugi(conn, periode)
    hitung = lambda q, *a: conn.execute(q, a).fetchone()[0]  # noqa: E731
    return {
        "periode": periode,
        "kas": s("1-101"),
        "piutang": s("1-201"),
        "utang": sum(s(k) for k in akun if akun[k]["jenis"] == "kewajiban"),
        "utang_rinci": {"royalti": s("2-101"), "gaji": s("2-102"), "vendor": s("2-103"), "lisensi": s("2-104")},
        "pendapatan": lr["pendapatan"],
        "total_beban": lr["total_beban"],
        "laba_rugi": lr["laba_rugi"],
        "panggilan_gagal": hitung("SELECT COUNT(*) FROM panggilan_keluar WHERE status = 'gagal'"),
        "invoice_belum": hitung("SELECT COUNT(*) FROM invoice WHERE status <> 'lunas'"),
        "invoice_lewat": hitung("SELECT COUNT(*) FROM invoice WHERE status = 'lewat_jatuh_tempo'"),
        "utang_menunggu": hitung("SELECT COUNT(*) FROM utang WHERE status = 'menunggu_bayar'"),
        "jumlah_jurnal": hitung("SELECT COUNT(*) FROM jurnal"),
        "neraca_seimbang": neraca_saldo(conn, periode)["seimbang"],
    }
