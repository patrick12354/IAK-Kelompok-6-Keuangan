"""Mesin jurnal: jurnal tidak pernah diketik manual, selalu dari pola di seed."""
from datetime import date

from .db import seed


class JurnalTidakSeimbang(Exception):
    pass


def hari_ini():
    return date.today().isoformat()


def nomor_berikut(conn, tabel, kolom, prefix):
    """Nomor urut dihitung dari isi tabel, jadi setelah reset kembali ke 0001."""
    row = conn.execute(f"SELECT MAX({kolom}) FROM {tabel} WHERE {kolom} LIKE ?", (prefix + "%",)).fetchone()
    terakhir = int(row[0][-4:]) if row[0] else 0
    return f"{prefix}{terakhir + 1:04d}"


_POLA = None


def pola(peristiwa):
    """'invoice_dibuat' -> [('D', '1-201'), ('K', '4-101')]"""
    global _POLA
    if _POLA is None:
        _POLA = {k: [(b.split()[0], b.split()[1]) for b in v] for k, v in seed()["pola_jurnal"].items()}
    return _POLA[peristiwa]


def catat_jurnal_bebas(conn, *, tanggal, periode, keterangan, sumber_jenis, sumber_id, baris):
    """baris = [(akun_kode, debit, kredit), ...]. Ditolak bila total debit != total kredit."""
    total_d = sum(d for _, d, _ in baris)
    total_k = sum(k for _, _, k in baris)
    if total_d != total_k or total_d <= 0:
        raise JurnalTidakSeimbang(f"debit {total_d} != kredit {total_k}")
    jid = nomor_berikut(conn, "jurnal", "jurnal_id", f"JRN-{tanggal[:4]}-")
    conn.execute("INSERT INTO jurnal (jurnal_id, tanggal, periode, keterangan, sumber_jenis, sumber_id) "
                 "VALUES (?,?,?,?,?,?)", (jid, tanggal, periode, keterangan, sumber_jenis, sumber_id))
    conn.executemany("INSERT INTO jurnal_baris (jurnal_id, akun_kode, debit, kredit) VALUES (?,?,?,?)",
                     [(jid, a, d, k) for a, d, k in baris])
    return jid


def catat_jurnal(conn, peristiwa, *, jumlah, periode, keterangan, sumber_jenis, sumber_id, tanggal=None):
    """Contoh: catat_jurnal(conn, 'invoice_lunas', jumlah=86990, ...). Dipanggil di dalam transaksi bisnis."""
    baris = [(akun, jumlah, 0) if dk == "D" else (akun, 0, jumlah) for dk, akun in pola(peristiwa)]
    return catat_jurnal_bebas(conn, tanggal=tanggal or hari_ini(), periode=periode, keterangan=keterangan,
                              sumber_jenis=sumber_jenis, sumber_id=sumber_id, baris=baris)
