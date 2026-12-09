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
    """Rupiah bulat. Angka desimal tanpa pecahan (mis. 500000.0 dari SCM) diterima sebagai bilangan bulat."""
    if isinstance(nilai, float) and nilai.is_integer():
        nilai = int(nilai)
    if isinstance(nilai, bool) or not isinstance(nilai, int) or nilai < 0 or (nilai == 0 and not boleh_nol):
        raise LayananError(400, f"{nama} harus bilangan bulat positif")
    return nilai


def _angka(nilai, nama):
    """Angka non-negatif (boleh desimal), dipakai untuk tarif per pemutaran."""
    if isinstance(nilai, bool) or not isinstance(nilai, (int, float)) or nilai < 0:
        raise LayananError(400, f"{nama} harus angka positif")
    return int(nilai) if float(nilai).is_integer() else nilai


def _objek(data, f):
    if not isinstance(data.get(f), dict):
        raise LayananError(400, f"{f} harus berupa objek")
    return data[f]


def teks_rekening(rek, nama_cadangan=None):
    """{"bank","nomor_rekening","atas_nama"} -> 'BCA 1234567890 a.n. PT X'. None bila nomor kosong."""
    if not isinstance(rek, dict):
        return None
    no = rek.get("nomor_rekening") or rek.get("no_rekening")
    if not no:
        return None
    return f"{rek.get('bank') or 'Bank'} {no} a.n. {rek.get('atas_nama') or nama_cadangan or '-'}"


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


# ------------------------------------------------------------------ utang (royalti, gaji, vendor, lisensi)
PERISTIWA_TERIMA = {"royalti": "royalti_diterima", "gaji": "penggajian_diterima", "vendor": "tagihan_vendor_diterima",
                    "lisensi": "pembelian_lisensi_diterima"}
PERISTIWA_BAYAR = {"royalti": "royalti_dibayar", "gaji": "penggajian_dibayar", "vendor": "tagihan_vendor_dibayar",
                   "lisensi": "pembelian_lisensi_dibayar"}
LABEL_JENIS = {"royalti": "royalti", "gaji": "penggajian", "vendor": "tagihan vendor", "lisensi": "pembelian lisensi"}
# Setelah dibayar, sistem asal diberi tahu lewat PUT ke path ini
PATH_STATUS = {"royalti": ("scm", "/v1/royalti/{}/status"), "lisensi": ("scm", "/v1/pembelian-lisensi/{}/status"),
               "gaji": ("hrm", "/v1/penggajian/{}/status")}


def _periode_dari(data):
    """Periode akrual tagihan SCM: dari 'periode' bila ada, else bulan tanggal_pengajuan, else bulan ini."""
    if data.get("periode"):
        return cek_periode(data["periode"])
    tgl = str(data.get("tanggal_pengajuan") or "")[:7]
    return tgl if RE_PERIODE.match(tgl) else hari_ini()[:7]


def _validasi_royalti_scm(data):
    """Format yang dikirim SCM (build_finance_payload di repo scm_spotify): satu lagu per tagihan royalti."""
    _wajib(data, ["id_royalti", "periode", "pemasok", "rincian", "total_royalti"])
    pemasok = _objek(data, "pemasok")
    _wajib(pemasok, ["id_pemasok", "nama"])
    jumlah = _rupiah(data["total_royalti"], "total_royalti")
    rincian = data["rincian"] if isinstance(data["rincian"], list) else [data["rincian"]]
    baris = []
    for i, r in enumerate(rincian, start=1):
        if not isinstance(r, dict):
            raise LayananError(400, f"rincian ke-{i} harus berupa objek")
        _wajib(r, ["id_lagu", "jumlah_pemutaran", "tarif_per_pemutaran"])
        putar = _rupiah(r["jumlah_pemutaran"], f"rincian ke-{i} jumlah_pemutaran", boleh_nol=True)
        tarif = _angka(r["tarif_per_pemutaran"], f"rincian ke-{i} tarif_per_pemutaran")
        sub = round(putar * tarif)
        judul = " - ".join(x for x in (r.get("judul_lagu"), r.get("artis")) if x) or None
        baris.append((str(r["id_lagu"]), judul, putar, tarif, sub))
    if abs(sum(b[4] for b in baris) - jumlah) > len(baris):  # toleransi pembulatan 1 rupiah per lagu
        raise LayananError(400, f"jumlah_pemutaran x tarif_per_pemutaran ({sum(b[4] for b in baris)}) "
                                f"tidak sama dengan total_royalti ({jumlah})")
    return {"ref": _teks(data, "id_royalti"), "periode": cek_periode(data["periode"]),
            "pihak_id": str(pemasok["id_pemasok"]), "nama_pihak": str(pemasok["nama"]), "jumlah": jumlah,
            "keterangan": f"{len(baris)} lagu" + (f", kontrak {rincian[0].get('id_kontrak')}" if rincian[0].get("id_kontrak") else ""),
            "rekening": teks_rekening(pemasok.get("rekening"), pemasok["nama"]), "rincian": baris}


def _validasi_royalti(data):
    if isinstance(data, dict) and "id_royalti" in data:
        return _validasi_royalti_scm(data)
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


def _validasi_lisensi(data):
    """Format yang dikirim SCM (build_license_purchase_payload): biaya lisensi hasil negosiasi kontrak."""
    _wajib(data, ["id_pembelian", "pemasok", "nominal"])
    pemasok = _objek(data, "pemasok")
    _wajib(pemasok, ["id_pemasok", "nama"])
    jumlah = _rupiah(data["nominal"], "nominal")
    k = data.get("kontrak") if isinstance(data.get("kontrak"), dict) else {}
    wilayah = k.get("wilayah")
    wilayah = ", ".join(wilayah) if isinstance(wilayah, list) else wilayah
    rincian_ket = " ".join(x for x in [
        f"{k.get('tanggal_mulai')} s.d. {k.get('tanggal_berakhir')}" if k.get("tanggal_mulai") else None,
        f"wilayah {wilayah}" if wilayah else None,
        f"tarif royalti {k['tarif_royalti']:g}/putar" if isinstance(k.get("tarif_royalti"), (int, float)) else None] if x)
    ket = " · ".join(x for x in [f"Kontrak {k['id_kontrak']}" if k.get("id_kontrak") else None,
                                 f"negosiasi {data['id_negosiasi']}" if data.get("id_negosiasi") else None] if x)
    return {"ref": _teks(data, "id_pembelian"), "periode": _periode_dari(data), "pihak_id": str(pemasok["id_pemasok"]),
            "nama_pihak": str(pemasok["nama"]), "jumlah": jumlah, "keterangan": ket or "Pembelian lisensi",
            "rekening": teks_rekening(pemasok.get("rekening"), pemasok["nama"]),
            "rincian": [(str(k.get("id_kontrak") or data["id_pembelian"]), rincian_ket or None, None, None, jumlah)]}


def _validasi_pegawai(rp, jumlah):
    """rincian_pegawai (opsional) dari HRM: gaji per orang, dipakai GET /v1/gaji?id_pegawai=."""
    if not isinstance(rp, list) or not rp:
        raise LayananError(400, "rincian_pegawai harus berupa daftar dan tidak boleh kosong")
    hasil, sudah = [], set()
    for i, r in enumerate(rp, start=1):
        if not isinstance(r, dict):
            raise LayananError(400, f"rincian_pegawai ke-{i} harus berupa objek")
        _wajib(r, ["id_pegawai", "gaji_pokok", "total"])
        pokok = _rupiah(r["gaji_pokok"], f"rincian_pegawai ke-{i} gaji_pokok")
        tunj = _rupiah(r.get("tunjangan") or 0, f"rincian_pegawai ke-{i} tunjangan", boleh_nol=True)
        pot = _rupiah(r.get("potongan") or 0, f"rincian_pegawai ke-{i} potongan", boleh_nol=True)
        total = _rupiah(r["total"], f"rincian_pegawai ke-{i} total")
        if pokok + tunj - pot != total:
            raise LayananError(400, f"rincian_pegawai ke-{i}: total harus gaji_pokok + tunjangan - potongan ({pokok + tunj - pot})")
        pid = str(r["id_pegawai"]).strip()
        if pid in sudah:
            raise LayananError(400, f"rincian_pegawai: id_pegawai {pid} muncul dua kali")
        sudah.add(pid)
        hasil.append((pid, r.get("nama"), r.get("divisi"), pokok, tunj, pot, total))
    if sum(h[6] for h in hasil) != jumlah:
        raise LayananError(400, f"total rincian_pegawai ({sum(h[6] for h in hasil)}) tidak sama dengan jumlah ({jumlah})")
    return hasil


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
    pegawai = _validasi_pegawai(data["rincian_pegawai"], jumlah) if data.get("rincian_pegawai") is not None else []
    return {"ref": _teks(data, "ref"), "periode": cek_periode(data["periode"]), "pihak_id": "HRM",
            "nama_pihak": f"Gaji karyawan ({n} orang)", "jumlah": jumlah, "keterangan": f"{n} karyawan",
            "rincian": baris, "pegawai": pegawai}


def _validasi_vendor(data):
    _wajib(data, ["ref", "vendor", "periode", "jumlah"])
    vendor = _teks(data, "vendor")
    return {"ref": _teks(data, "ref"), "periode": cek_periode(data["periode"]), "pihak_id": vendor,
            "nama_pihak": vendor, "jumlah": _rupiah(data["jumlah"]), "keterangan": data.get("keterangan") or "Biaya CDN/cloud",
            "rincian": []}


VALIDASI = {"royalti": _validasi_royalti, "gaji": _validasi_gaji, "vendor": _validasi_vendor,
            "lisensi": _validasi_lisensi}


def buat_utang(conn, pengirim, jenis, data):
    v = VALIDASI[jenis](data)
    uid = v["ref"]  # ID utang = ref pengirim, supaya panggilan balik memakai ID milik mereka

    def ada():
        return conn.execute("SELECT utang_id FROM utang WHERE (pengirim = ? AND ref = ?) OR utang_id = ?",
                            (pengirim, v["ref"], uid)).fetchone()

    if ada():
        raise LayananError(409, f"ref {v['ref']} dari {pengirim} sudah tercatat", utang_id=uid, id_tagihan=uid)
    _mulai(conn)
    try:
        conn.execute("INSERT INTO utang (utang_id, jenis, pengirim, ref, pihak_id, nama_pihak, periode, jumlah, "
                     "keterangan, rekening_tujuan, status, dibuat_pada) VALUES (?,?,?,?,?,?,?,?,?,?, 'menunggu_bayar', ?)",
                     (uid, jenis, pengirim, v["ref"], v["pihak_id"], v["nama_pihak"], v["periode"], v["jumlah"],
                      v["keterangan"], v.get("rekening"), hari_ini()))
        conn.executemany("INSERT INTO utang_rincian (utang_id, kode, keterangan, jumlah_putar, tarif, subtotal) "
                         "VALUES (?,?,?,?,?,?)", [(uid, *b) for b in v["rincian"]])
        conn.executemany("INSERT INTO gaji_pegawai (utang_id, id_pegawai, nama, divisi, gaji_pokok, tunjangan, potongan, "
                         "total) VALUES (?,?,?,?,?,?,?,?)", [(uid, *p) for p in v.get("pegawai", [])])
        catat_jurnal(conn, PERISTIWA_TERIMA[jenis], jumlah=v["jumlah"], periode=v["periode"],
                     keterangan=f"Utang {LABEL_JENIS[jenis]} {uid} {v['nama_pihak']}",
                     sumber_jenis="utang", sumber_id=uid)
        conn.execute("COMMIT")
    except sqlite3.IntegrityError:
        conn.execute("ROLLBACK")
        if ada():
            raise LayananError(409, f"ref {v['ref']} dari {pengirim} sudah tercatat", utang_id=uid, id_tagihan=uid)
        raise
    except Exception:
        conn.execute("ROLLBACK")
        raise
    # id_tagihan: field yang dibaca SCM sebagai nomor tagihan Keuangan (referensi_keuangan di SCM)
    return {"utang_id": uid, "id_tagihan": uid, "status": "menunggu_bayar"}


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
    """Rekening pemasok diambil dari SCM (GET /v1/pemasok/{id}). Tanpa rekening, utang pemasok tidak bisa dibayar.

    Respons SCM: {"status": "sukses", "data": {"nama", "rekening": {"bank", "nomor_rekening", "atas_nama"}}}.
    Bentuk datar lama {"bank", "no_rekening"} tetap diterima.
    """
    h = klien_keluar.panggil(conn, "scm", "GET", f"/v1/pemasok/{utang['pihak_id']}", antrekan=False)
    if not h.ok:
        return None, h.pesan
    d = h.data.get("data") if isinstance(h.data.get("data"), dict) else h.data
    nama = d.get("nama") or d.get("nama_pemasok") or utang["nama_pihak"]
    rek = d.get("rekening") if isinstance(d.get("rekening"), dict) else {
        "bank": d.get("bank"), "nomor_rekening": d.get("no_rekening") or d.get("rekening"), "atas_nama": nama}
    teks = teks_rekening(rek, nama)
    if not teks:
        return None, "SCM tidak mengirim nomor rekening pemasok"
    return teks, None


def bayar_utang(conn, utang_id):
    u = conn.execute("SELECT * FROM utang WHERE utang_id = ?", (utang_id,)).fetchone()
    if u is None:
        raise LayananError(404, f"utang {utang_id} tidak ditemukan")
    if u["status"] != "menunggu_bayar":
        raise LayananError(409, f"{utang_id} sudah dibayar")
    rekening = u["rekening_tujuan"]  # tagihan SCM sudah membawa rekening pemasok
    if u["jenis"] in ("royalti", "lisensi") and not rekening:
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
    # tanggal_bayar + referensi_pembayaran: nama field yang dibaca SCM; dibayar_pada untuk HRM
    body = {"status": "dibayar", "tanggal_bayar": tgl, "dibayar_pada": tgl, "referensi_pembayaran": pid,
            "catatan": f"Dibayar Keuangan ke {rekening}" if rekening else "Dibayar Keuangan"}
    if u["jenis"] in PATH_STATUS:
        mitra, path = PATH_STATUS[u["jenis"]]
        h = klien_keluar.panggil(conn, mitra, "PUT", path.format(utang_id), body,
                                 keterangan=f"Tandai {LABEL_JENIS[u['jenis']]} {utang_id} dibayar")
        hasil["panggilan"] = h.ringkas()
    return hasil


# ------------------------------------------------------------------ gaji per pegawai (dibaca SCM)
STATUS_BAYAR_GAJI = {"menunggu_bayar": "belum dibayar", "dibayar": "dibayar"}


def gaji_pegawai(conn, id_pegawai):
    """Slip gaji satu pegawai per periode, dari rincian_pegawai yang dikirim HRM bersama penggajian."""
    if not id_pegawai or not str(id_pegawai).strip():
        raise LayananError(400, "parameter id_pegawai wajib diisi, contoh /v1/gaji?id_pegawai=EMP-002")
    id_pegawai = str(id_pegawai).strip()
    rows = conn.execute("""SELECT u.periode, u.utang_id, u.status, u.dibayar_pada, g.nama, g.divisi,
                                  g.gaji_pokok, g.tunjangan, g.potongan, g.total
                           FROM gaji_pegawai g JOIN utang u ON u.utang_id = g.utang_id
                           WHERE g.id_pegawai = ? ORDER BY u.periode DESC""", (id_pegawai,)).fetchall()
    data = [{"periode": r["periode"], "id_penggajian": r["utang_id"], "nama": r["nama"], "divisi": r["divisi"],
             "gaji_pokok": r["gaji_pokok"], "tunjangan": r["tunjangan"], "potongan": r["potongan"], "total": r["total"],
             "status_bayar": STATUS_BAYAR_GAJI[r["status"]], "tanggal_bayar": r["dibayar_pada"]} for r in rows]
    return {"id_pegawai": id_pegawai, "total": len(data), "data": data}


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
