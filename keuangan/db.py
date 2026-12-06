"""Koneksi SQLite, skema 11 tabel, data awal, dan reset demo."""
import json
import sqlite3
from pathlib import Path

from flask import current_app, g
from werkzeug.security import generate_password_hash

SEED = Path(__file__).resolve().parent / "seed" / "keuangan.json"

SALDO_NORMAL = {"aset": "debit", "beban": "debit", "kewajiban": "kredit", "ekuitas": "kredit", "pendapatan": "kredit"}

SKEMA = """
CREATE TABLE IF NOT EXISTS akun (
    kode         TEXT PRIMARY KEY,
    nama         TEXT NOT NULL,
    jenis        TEXT NOT NULL CHECK (jenis IN ('aset','kewajiban','ekuitas','pendapatan','beban')),
    saldo_normal TEXT NOT NULL CHECK (saldo_normal IN ('debit','kredit'))
);

CREATE TABLE IF NOT EXISTS invoice (
    invoice_id     TEXT PRIMARY KEY,
    pengirim       TEXT NOT NULL,
    ref            TEXT NOT NULL,
    langganan_id   TEXT NOT NULL,
    pelanggan_id   TEXT NOT NULL,
    nama_pelanggan TEXT NOT NULL,
    paket_id       TEXT NOT NULL,
    periode        TEXT NOT NULL,
    jumlah         INTEGER NOT NULL CHECK (jumlah > 0),
    jatuh_tempo    TEXT NOT NULL,
    status         TEXT NOT NULL CHECK (status IN ('belum_bayar','lunas','lewat_jatuh_tempo')),
    dibuat_pada    TEXT NOT NULL,
    dibayar_pada   TEXT,
    UNIQUE (pengirim, ref)
);

CREATE TABLE IF NOT EXISTS utang (
    utang_id     TEXT PRIMARY KEY,
    jenis        TEXT NOT NULL CHECK (jenis IN ('royalti','gaji','vendor')),
    pengirim     TEXT NOT NULL,
    ref          TEXT NOT NULL,
    pihak_id     TEXT NOT NULL,
    nama_pihak   TEXT NOT NULL,
    periode      TEXT NOT NULL,
    jumlah       INTEGER NOT NULL CHECK (jumlah > 0),
    keterangan   TEXT,
    status       TEXT NOT NULL CHECK (status IN ('menunggu_bayar','dibayar')),
    dibuat_pada  TEXT NOT NULL,
    dibayar_pada TEXT,
    UNIQUE (pengirim, ref)
);

CREATE TABLE IF NOT EXISTS utang_rincian (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    utang_id     TEXT NOT NULL REFERENCES utang(utang_id) ON DELETE CASCADE,
    kode         TEXT NOT NULL,
    keterangan   TEXT,
    jumlah_putar INTEGER,
    tarif        INTEGER,
    subtotal     INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS pembayaran (
    pembayaran_id   TEXT PRIMARY KEY,
    dokumen_jenis   TEXT NOT NULL CHECK (dokumen_jenis IN ('invoice','royalti','gaji','vendor')),
    dokumen_id      TEXT NOT NULL UNIQUE,
    jumlah          INTEGER NOT NULL CHECK (jumlah > 0),
    tanggal         TEXT NOT NULL,
    rekening_tujuan TEXT
);

CREATE TABLE IF NOT EXISTS jurnal (
    jurnal_id    TEXT PRIMARY KEY,
    tanggal      TEXT NOT NULL,
    periode      TEXT NOT NULL,
    keterangan   TEXT NOT NULL,
    sumber_jenis TEXT NOT NULL,
    sumber_id    TEXT
);

CREATE TABLE IF NOT EXISTS jurnal_baris (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    jurnal_id TEXT NOT NULL REFERENCES jurnal(jurnal_id) ON DELETE CASCADE,
    akun_kode TEXT NOT NULL REFERENCES akun(kode),
    debit     INTEGER NOT NULL DEFAULT 0 CHECK (debit >= 0),
    kredit    INTEGER NOT NULL DEFAULT 0 CHECK (kredit >= 0)
);

CREATE TABLE IF NOT EXISTS klien (
    client_id   TEXT PRIMARY KEY,
    secret_hash TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS token (
    token       TEXT PRIMARY KEY,
    client_id   TEXT NOT NULL REFERENCES klien(client_id) ON DELETE CASCADE,
    kedaluwarsa REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS log_api (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    waktu       TEXT NOT NULL,
    arah        TEXT NOT NULL CHECK (arah IN ('masuk','keluar')),
    mitra       TEXT,
    metode      TEXT NOT NULL,
    path        TEXT NOT NULL,
    status_code INTEGER,
    durasi_ms   INTEGER,
    req_body    TEXT,
    resp_body   TEXT
);

CREATE TABLE IF NOT EXISTS panggilan_keluar (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    tujuan         TEXT NOT NULL,
    metode         TEXT NOT NULL,
    path           TEXT NOT NULL,
    body           TEXT,
    keterangan     TEXT,
    status         TEXT NOT NULL CHECK (status IN ('gagal','berhasil')),
    percobaan      INTEGER NOT NULL DEFAULT 1,
    error_terakhir TEXT,
    dibuat_pada    TEXT NOT NULL,
    diperbarui_pada TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_jurnal_periode ON jurnal(periode);
CREATE INDEX IF NOT EXISTS ix_baris_akun ON jurnal_baris(akun_kode);
"""

TABEL_TRANSAKSI = ["jurnal_baris", "jurnal", "pembayaran", "utang_rincian", "utang", "invoice",
                   "panggilan_keluar", "log_api"]


def connect(path):
    conn = sqlite3.connect(path, timeout=10, isolation_level=None)  # autocommit; transaksi eksplisit
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def get_db():
    if "db" not in g:
        g.db = connect(current_app.config["DATABASE"])
    return g.db


def close_db(_exc=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def seed():
    return json.loads(SEED.read_text(encoding="utf-8"))


def muat_data_awal(conn):
    """Isi akun dan jurnal saldo awal. Dipanggil saat database kosong dan saat reset."""
    from .jurnal import catat_jurnal_bebas  # hindari import melingkar

    s = seed()
    for a in s["akun"]:
        conn.execute("INSERT OR REPLACE INTO akun (kode, nama, jenis, saldo_normal) VALUES (?,?,?,?)",
                     (a["kode"], a["nama"], a["jenis"], SALDO_NORMAL[a["jenis"]]))
    sa = s["saldo_awal"]
    baris = [(k, v, 0) for k, v in sa["debit"].items()] + [(k, 0, v) for k, v in sa["kredit"].items()]
    catat_jurnal_bebas(conn, tanggal=sa["tanggal"], periode=sa["tanggal"][:7],
                       keterangan="Saldo awal (setoran modal)", sumber_jenis="saldo_awal", sumber_id=None,
                       baris=baris)


def init_db(conn, klien_masuk):
    conn.executescript(SKEMA)
    conn.execute("BEGIN IMMEDIATE")
    try:
        # secret klien disimpan dalam bentuk hash; disinkronkan dengan config setiap start
        for cid, secret in klien_masuk.items():
            conn.execute("INSERT INTO klien (client_id, secret_hash) VALUES (?, ?) "
                         "ON CONFLICT(client_id) DO UPDATE SET secret_hash = excluded.secret_hash",
                         (cid, generate_password_hash(secret)))
        if conn.execute("SELECT COUNT(*) FROM akun").fetchone()[0] == 0:
            muat_data_awal(conn)
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


def reset_demo(conn):
    """Hapus semua transaksi, muat ulang akun dan saldo awal. Tabel klien dan token tidak disentuh."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        for t in TABEL_TRANSAKSI:
            conn.execute(f"DELETE FROM {t}")
        conn.execute("DELETE FROM akun")
        conn.execute("DELETE FROM sqlite_sequence WHERE name IN ('jurnal_baris','utang_rincian','log_api','panggilan_keluar')")
        muat_data_awal(conn)
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
