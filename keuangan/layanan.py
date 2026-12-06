"""Lapisan layanan: aturan bisnis yang dipakai bersama oleh API (/v1) dan tampilan (/ui).

Aturan utama:
1. Pasangan (pengirim, ref) yang sama ditolak 409 (dijaga juga oleh UNIQUE di database).
2. Dokumen + pembayaran + jurnal ditulis dalam satu transaksi database.
3. Pembayaran disimpan dulu, baru sistem asal diberi tahu. Gagal memberi tahu tidak membatalkan pembayaran.
"""
import re
import sqlite3
from datetime import date

from . import klien_keluar
from .jurnal import catat_jurnal, hari_ini, nomor_berikut

RE_PERIODE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
RE_TANGGAL = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class LayananError(Exception):
    def __init__(self, status, pesan, **extra):
        super().__init__(pesan)
        self.status = status
        self.pesan = pesan
        self.extra = extra

    def body(self):
        return {"error": self.pesan, **self.extra}


# ------------------------------------------------------------------ validasi
def _wajib(data, fields):
    if not isinstance(data, dict):
        raise LayananError(400, "body harus berupa objek JSON")
    kurang = [f for f in fields if data.get(f) in (None, "")]
    if kurang:
        raise LayananError(400, f"field wajib belum diisi: {', '.join(kurang)}")


def _teks(data, f):
    if not isinstance(data[f], str) or not data[f].strip():
        raise LayananError(400, f"{f} harus berupa teks")
    return data[f].strip()


def _rupiah(nilai, nama="jumlah", boleh_nol=False):
    if isinstance(nilai, bool) or not isinstance(nilai, int) or nilai < 0 or (nilai == 0 and not boleh_nol):
        raise LayananError(400, f"{nama} harus bilangan bulat positif")
    return nilai


def cek_periode(nilai, nama="periode"):
    if not isinstance(nilai, str) or not RE_PERIODE.match(nilai):
        raise LayananError(400, f"{nama} harus berformat YYYY-MM")
    return nilai


def cek_tanggal(nilai, nama="tanggal"):
    try:
        if not isinstance(nilai, str) or not RE_TANGGAL.match(nilai):
            raise ValueError
        date.fromisoformat(nilai)
    except ValueError:
        raise LayananError(400, f"{nama} harus berformat YYYY-MM-DD")
    return nilai


def _mulai(conn):
    conn.execute("BEGIN IMMEDIATE")


# ------------------------------------------------------------------ invoice (dari CRM)
def _invoice_dari_ref(conn, pengirim, ref):
    return conn.execute("SELECT invoice_id FROM invoice WHERE pengirim = ? AND ref = ?", (pengirim, ref)).fetchone()


def buat_invoice(conn, pengirim, data):
    _wajib(data, ["ref", "langganan_id", "pelanggan_id", "nama_pelanggan", "paket_id", "periode", "jumlah", "jatuh_tempo"])
    v = {f: _teks(data, f) for f in ["ref", "langganan_id", "pelanggan_id", "nama_pelanggan", "paket_id"]}
    v["periode"] = cek_periode(data["periode"])
    v["jumlah"] = _rupiah(data["jumlah"])
    v["jatuh_tempo"] = cek_tanggal(data["jatuh_tempo"], "jatuh_tempo")

    def duplikat(row):
        return LayananError(409, f"ref {v['ref']} dari {pengirim} sudah tercatat", invoice_id=row["invoice_id"])

    if (row := _invoice_dari_ref(conn, pengirim, v["ref"])) is not None:
        raise duplikat(row)
    _mulai(conn)
    try:
        iid = nomor_berikut(conn, "invoice", "invoice_id", f"INV-{v['periode'][:4]}-")
        conn.execute("INSERT INTO invoice (invoice_id, pengirim, ref, langganan_id, pelanggan_id, nama_pelanggan, "
                     "paket_id, periode, jumlah, jatuh_tempo, status, dibuat_pada) "
                     "VALUES (?,?,?,?,?,?,?,?,?,?, 'belum_bayar', ?)",
                     (iid, pengirim, v["ref"], v["langganan_id"], v["pelanggan_id"], v["nama_pelanggan"],
                      v["paket_id"], v["periode"], v["jumlah"], v["jatuh_tempo"], hari_ini()))
        catat_jurnal(conn, "invoice_dibuat", jumlah=v["jumlah"], periode=v["periode"],
                     keterangan=f"Invoice {iid} {v['nama_pelanggan']} ({v['paket_id']})",
                     sumber_jenis="invoice", sumber_id=iid)
        conn.execute("COMMIT")
    except sqlite3.IntegrityError:
        conn.execute("ROLLBACK")
        row = _invoice_dari_ref(conn, pengirim, v["ref"])
        if row is not None:  # dua kiriman sama datang hampir bersamaan
            raise duplikat(row)
        raise
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return {"invoice_id": iid, "status": "belum_bayar"}


def ambil_invoice(conn, invoice_id):
    row = conn.execute("SELECT * FROM invoice WHERE invoice_id = ?", (invoice_id,)).fetchone()
    if row is None:
        raise LayananError(404, f"invoice {invoice_id} tidak ditemukan")
    d = dict(row)
    d.pop("pengirim", None)
    return d


# ------------------------------------------------------------------ utang (royalti, gaji, vendor)
PERISTIWA_TERIMA = {"royalti": "royalti_diterima", "gaji": "penggajian_diterima", "vendor": "tagihan_vendor_diterima"}
PERISTIWA_BAYAR = {"royalti": "royalti_dibayar", "gaji": "penggajian_dibayar", "vendor": "tagihan_vendor_dibayar"}
LABEL_JENIS = {"royalti": "royalti", "gaji": "penggajian", "vendor": "tagihan vendor"}


def _validasi_royalti(data):
    _wajib(data, ["ref", "periode", "pemasok_id", "nama_pemasok", "jumlah", "rincian"])
    jumlah = _rupiah(data["jumlah"])
    rincian = data["rincian"]
    if not isinstance(rincian, list) or not rincian:
        raise LayananError(400, "rincian harus berupa daftar dan tidak boleh kosong")
    baris = []
    for i, r in enumerate(rincian, start=1):
        if not isinstance(r, dict):
            raise LayananError(400, f"rincian ke-{i} harus berupa objek")
        _wajib(r, ["konten_id", "jumlah_putar", "tarif", "subtotal"])
        putar = _rupiah(r["jumlah_putar"], f"rincian ke-{i} jumlah_putar", boleh_nol=True)
        tarif = _rupiah(r["tarif"], f"rincian ke-{i} tarif", boleh_nol=True)
        sub = _rupiah(r["subtotal"], f"rincian ke-{i} subtotal", boleh_nol=True)
        if putar * tarif != sub:
            raise LayananError(400, f"rincian ke-{i}: subtotal harus jumlah_putar x tarif ({putar * tarif})")
        baris.append((str(r["konten_id"]), r.get("judul"), putar, tarif, sub))
    if sum(b[4] for b in baris) != jumlah:
        raise LayananError(400, f"total subtotal rincian ({sum(b[4] for b in baris)}) tidak sama dengan jumlah ({jumlah})")
    return {"ref": _teks(data, "ref"), "periode": cek_periode(data["periode"]), "pihak_id": _teks(data, "pemasok_id"),
            "nama_pihak": _teks(data, "nama_pemasok"), "jumlah": jumlah, "keterangan": f"{len(baris)} lagu",
            "rincian": baris}


def _validasi_gaji(data):
    _wajib(data, ["ref", "periode", "jumlah_karyawan", "jumlah", "rincian_divisi"])
    jumlah = _rupiah(data["jumlah"])
    n = _rupiah(data["jumlah_karyawan"], "jumlah_karyawan")
    rd = data["rincian_divisi"]
    if isinstance(rd, dict):  # bentuk {"ENG": 108900000, ...} juga diterima
        rd = [{"divisi": k, "jumlah": v} for k, v in rd.items()]
    if not isinstance(rd, list) or not rd:
        raise LayananError(400, "rincian_divisi harus berupa daftar dan tidak boleh kosong")
    baris = []
    for i, r in enumerate(rd, start=1):
        if not isinstance(r, dict):
            raise LayananError(400, f"rincian_divisi ke-{i} harus berupa objek")
        _wajib(r, ["divisi", "jumlah"])
        baris.append((str(r["divisi"]), r.get("nama_divisi"), None, None, _rupiah(r["jumlah"], f"rincian_divisi ke-{i} jumlah")))
    if sum(b[4] for b in baris) != jumlah:
        raise LayananError(400, f"total rincian_divisi ({sum(b[4] for b in baris)}) tidak sama dengan jumlah ({jumlah})")
    return {"ref": _teks(data, "ref"), "periode": cek_periode(data["periode"]), "pihak_id": "HRM",
            "nama_pihak": f"Gaji karyawan ({n} orang)", "jumlah": jumlah, "keterangan": f"{n} karyawan",
            "rincian": baris}


def _validasi_vendor(data):
    _wajib(data, ["ref", "vendor", "periode", "jumlah"])
    vendor = _teks(data, "vendor")
    return {"ref": _teks(data, "ref"), "periode": cek_periode(data["periode"]), "pihak_id": vendor,
            "nama_pihak": vendor, "jumlah": _rupiah(data["jumlah"]), "keterangan": data.get("keterangan") or "Biaya CDN/cloud",
            "rincian": []}


VALIDASI = {"royalti": _validasi_royalti, "gaji": _validasi_gaji, "vendor": _validasi_vendor}


def buat_utang(conn, pengirim, jenis, data):
    v = VALIDASI[jenis](data)
    uid = v["ref"]  # ID utang = ref pengirim, supaya panggilan balik memakai ID milik mereka

    def ada():
        return conn.execute("SELECT utang_id FROM utang WHERE (pengirim = ? AND ref = ?) OR utang_id = ?",
                            (pengirim, v["ref"], uid)).fetchone()

    if ada():
        raise LayananError(409, f"ref {v['ref']} dari {pengirim} sudah tercatat", utang_id=uid)
    _mulai(conn)
    try:
        conn.execute("INSERT INTO utang (utang_id, jenis, pengirim, ref, pihak_id, nama_pihak, periode, jumlah, "
                     "keterangan, status, dibuat_pada) VALUES (?,?,?,?,?,?,?,?,?, 'menunggu_bayar', ?)",
                     (uid, jenis, pengirim, v["ref"], v["pihak_id"], v["nama_pihak"], v["periode"], v["jumlah"],
                      v["keterangan"], hari_ini()))
        conn.executemany("INSERT INTO utang_rincian (utang_id, kode, keterangan, jumlah_putar, tarif, subtotal) "
                         "VALUES (?,?,?,?,?,?)", [(uid, *b) for b in v["rincian"]])
        catat_jurnal(conn, PERISTIWA_TERIMA[jenis], jumlah=v["jumlah"], periode=v["periode"],
                     keterangan=f"Utang {LABEL_JENIS[jenis]} {uid} {v['nama_pihak']}",
                     sumber_jenis="utang", sumber_id=uid)
        conn.execute("COMMIT")
    except sqlite3.IntegrityError:
        conn.execute("ROLLBACK")
        if ada():
            raise LayananError(409, f"ref {v['ref']} dari {pengirim} sudah tercatat", utang_id=uid)
        raise
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return {"utang_id": uid, "status": "menunggu_bayar"}


# ------------------------------------------------------------------ pembayaran
def _catat_pembayaran(conn, jenis, dokumen_id, jumlah, rekening=None):
    tgl = hari_ini()
    pid = nomor_berikut(conn, "pembayaran", "pembayaran_id", f"PAY-{tgl[:4]}-")
    conn.execute("INSERT INTO pembayaran (pembayaran_id, dokumen_jenis, dokumen_id, jumlah, tanggal, rekening_tujuan) "
                 "VALUES (?,?,?,?,?,?)", (pid, jenis, dokumen_id, jumlah, tgl, rekening))
    return pid, tgl


def bayar_invoice(conn, invoice_id):
    _mulai(conn)
    try:
        inv = conn.execute("SELECT * FROM invoice WHERE invoice_id = ?", (invoice_id,)).fetchone()
        if inv is None:
            raise LayananError(404, f"invoice {invoice_id} tidak ditemukan")
        if inv["status"] not in ("belum_bayar", "lewat_jatuh_tempo"):
            raise LayananError(409, f"invoice {invoice_id} sudah lunas")
        pid, tgl = _catat_pembayaran(conn, "invoice", invoice_id, inv["jumlah"])
        conn.execute("UPDATE invoice SET status = 'lunas', dibayar_pada = ? WHERE invoice_id = ?", (tgl, invoice_id))
        jid = catat_jurnal(conn, "invoice_lunas", jumlah=inv["jumlah"], periode=inv["periode"],
                           keterangan=f"Pelunasan {invoice_id} {inv['nama_pelanggan']}",
                           sumber_jenis="pembayaran", sumber_id=pid)
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    # baru setelah pembayaran tersimpan, CRM diberi tahu
    h = klien_keluar.panggil(conn, "crm", "PUT", f"/v1/langganan/{inv['langganan_id']}/status",
                             {"status": "aktif", "invoice_id": invoice_id, "dibayar_pada": tgl},
                             keterangan=f"Aktifkan {inv['langganan_id']} setelah {invoice_id} lunas")
    return {"invoice_id": invoice_id, "pembayaran_id": pid, "jurnal_id": jid, "status": "lunas", "panggilan": h.ringkas()}


def ambil_rekening(conn, utang):
    """Rekening pemasok diambil dari SCM. Tanpa rekening, royalti tidak bisa dibayar."""
    h = klien_keluar.panggil(conn, "scm", "GET", f"/v1/pemasok/{utang['pihak_id']}", antrekan=False)
    if not h.ok:
        return None, h.pesan
    d = h.data
    no = d.get("no_rekening") or d.get("rekening")
    if not no:
        return None, "SCM tidak mengirim nomor rekening pemasok"
    nama = d.get("nama") or d.get("nama_pemasok") or utang["nama_pihak"]
    return f"{d.get('bank') or 'Bank'} {no} a.n. {nama}", None


def bayar_utang(conn, utang_id):
    u = conn.execute("SELECT * FROM utang WHERE utang_id = ?", (utang_id,)).fetchone()
    if u is None:
        raise LayananError(404, f"utang {utang_id} tidak ditemukan")
    if u["status"] != "menunggu_bayar":
        raise LayananError(409, f"{utang_id} sudah dibayar")
    rekening = None
    if u["jenis"] == "royalti":
        rekening, err = ambil_rekening(conn, u)
        if rekening is None:
            raise LayananError(502, f"Rekening pemasok belum bisa diambil: {err}")
    _mulai(conn)
    try:
        u = conn.execute("SELECT * FROM utang WHERE utang_id = ?", (utang_id,)).fetchone()
        if u["status"] != "menunggu_bayar":  # cek ulang di dalam transaksi (klik ganda / dua tab)
            raise LayananError(409, f"{utang_id} sudah dibayar")
        pid, tgl = _catat_pembayaran(conn, u["jenis"], utang_id, u["jumlah"], rekening)
        conn.execute("UPDATE utang SET status = 'dibayar', dibayar_pada = ? WHERE utang_id = ?", (tgl, utang_id))
        jid = catat_jurnal(conn, PERISTIWA_BAYAR[u["jenis"]], jumlah=u["jumlah"], periode=u["periode"],
                           keterangan=f"Pembayaran {LABEL_JENIS[u['jenis']]} {utang_id} {u['nama_pihak']}",
                           sumber_jenis="pembayaran", sumber_id=pid)
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    hasil = {"utang_id": utang_id, "pembayaran_id": pid, "jurnal_id": jid, "status": "dibayar",
             "rekening_tujuan": rekening, "panggilan": None}
    body = {"status": "dibayar", "dibayar_pada": tgl}
    if u["jenis"] == "royalti":
        h = klien_keluar.panggil(conn, "scm", "PUT", f"/v1/royalti/{utang_id}/status", body,
                                 keterangan=f"Tandai royalti {utang_id} dibayar")
        hasil["panggilan"] = h.ringkas()
    elif u["jenis"] == "gaji":
        h = klien_keluar.panggil(conn, "hrm", "PUT", f"/v1/penggajian/{utang_id}/status", body,
                                 keterangan=f"Tandai penggajian {utang_id} dibayar")
        hasil["panggilan"] = h.ringkas()
    return hasil


# ------------------------------------------------------------------ fitur A: jatuh tempo
def cek_jatuh_tempo(conn, tanggal_acuan=None):
    tanggal_acuan = cek_tanggal(tanggal_acuan or hari_ini(), "tanggal acuan")
    _mulai(conn)
    try:
        rows = conn.execute("SELECT * FROM invoice WHERE status = 'belum_bayar' AND jatuh_tempo < ? ORDER BY invoice_id",
                            (tanggal_acuan,)).fetchall()
        conn.executemany("UPDATE invoice SET status = 'lewat_jatuh_tempo' WHERE invoice_id = ?",
                         [(r["invoice_id"],) for r in rows])
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    hasil = []
    for r in rows:  # tidak ada jurnal baru: piutangnya sama, hanya risikonya yang berubah
        h = klien_keluar.panggil(conn, "crm", "PUT", f"/v1/langganan/{r['langganan_id']}/status",
                                 {"status": "ditangguhkan", "invoice_id": r["invoice_id"],
                                  "alasan": "invoice lewat jatuh tempo"},
                                 keterangan=f"Tangguhkan {r['langganan_id']} ({r['invoice_id']} lewat jatuh tempo)")
        hasil.append({"invoice_id": r["invoice_id"], "langganan_id": r["langganan_id"], "panggilan": h.ringkas()})
    return {"tanggal_acuan": tanggal_acuan, "diproses": hasil}
