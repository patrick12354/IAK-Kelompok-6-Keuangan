"""Unduh PDF: invoice, voucher utang, jurnal umum, buku besar, laporan, dan rekap buku keuangan lengkap.

Semua angka diambil dari fungsi yang sama dengan tampilan web (laporan.py), jadi PDF selalu sama dengan layar.
PDF dibuat di server dengan reportlab (murni Python, tanpa pustaka sistem).
"""
import io
from datetime import datetime

from flask import Blueprint, abort, current_app, request, send_file
from reportlab.lib import colors
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas as rl_canvas
from reportlab.platypus import (CondPageBreak, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table,
                                TableStyle)

from . import laporan
from .db import get_db
from .jurnal import hari_ini
from .ui import JENIS_UTANG, periode_nama, rp, tgl

bp = Blueprint("pdf", __name__, url_prefix="/ui/pdf")

# ------------------------------------------------------------------ gaya
HIJAU = colors.HexColor("#1DB954")
HIJAU_TUA = colors.HexColor("#0F7A36")
HIJAU_MUDA = colors.HexColor("#EAF9F0")
TINTA = colors.HexColor("#121212")
TINTA_2 = colors.HexColor("#3F3F46")
REDUP = colors.HexColor("#71717A")
GARIS = colors.HexColor("#E4E4E7")
LATAR = colors.HexColor("#F4F4F5")
MERAH = colors.HexColor("#C2261D")
AMBER = colors.HexColor("#A15C07")

LEBAR, TINGGI = A4
MARGIN = 18 * mm
ISI = LEBAR - 2 * MARGIN

S = {
    "judul": ParagraphStyle("judul", fontName="Helvetica-Bold", fontSize=20, leading=24, textColor=TINTA),
    "sub": ParagraphStyle("sub", fontName="Helvetica", fontSize=10, leading=14, textColor=REDUP),
    "h2": ParagraphStyle("h2", fontName="Helvetica-Bold", fontSize=12.5, leading=16, textColor=TINTA,
                         spaceBefore=10, spaceAfter=6),
    "teks": ParagraphStyle("teks", fontName="Helvetica", fontSize=9, leading=12.5, textColor=TINTA_2),
    "kecil": ParagraphStyle("kecil", fontName="Helvetica", fontSize=8, leading=11, textColor=REDUP),
    "sel": ParagraphStyle("sel", fontName="Helvetica", fontSize=8.5, leading=11, textColor=TINTA),
    "sel_b": ParagraphStyle("sel_b", fontName="Helvetica-Bold", fontSize=8.5, leading=11, textColor=TINTA),
    "label": ParagraphStyle("label", fontName="Helvetica-Bold", fontSize=7.5, leading=10, textColor=REDUP),
    "nilai": ParagraphStyle("nilai", fontName="Helvetica-Bold", fontSize=10, leading=13, textColor=TINTA),
    "angka_besar": ParagraphStyle("angka_besar", fontName="Helvetica-Bold", fontSize=15, leading=19, textColor=TINTA),
    "kanan": ParagraphStyle("kanan", fontName="Helvetica", fontSize=8.5, leading=11, alignment=TA_RIGHT),
}

STATUS = {
    "lunas": ("LUNAS", HIJAU_TUA), "dibayar": ("DIBAYAR", HIJAU_TUA),
    "belum_bayar": ("BELUM BAYAR", AMBER), "menunggu_bayar": ("MENUNGGU BAYAR", AMBER),
    "lewat_jatuh_tempo": ("LEWAT JATUH TEMPO", MERAH),
}


def _p(teks, gaya="sel"):
    return Paragraph(str(teks if teks not in (None, "") else "-"), S[gaya])


def _angka(n):
    """Angka akuntansi tanpa 'Rp' untuk kolom tabel: 1.250.000, negatif dalam kurung, 0 jadi '-'."""
    if not n:
        return "-"
    s = f"{abs(int(n)):,}".replace(",", ".")
    return f"({s})" if n < 0 else s


def _tabel(data, lebar, kanan=(), total_baris=(), zebra=True, kepala=True):
    """Tabel bergaya seragam. `kanan` = indeks kolom angka, `total_baris` = indeks baris yang ditebalkan."""
    t = Table(data, colWidths=lebar, repeatRows=1 if kepala else 0)
    gaya = [
        ("FONT", (0, 0), (-1, -1), "Helvetica", 8.5),
        ("TEXTCOLOR", (0, 0), (-1, -1), TINTA),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("LINEBELOW", (0, 0), (-1, -1), 0.4, GARIS),
    ]
    if kepala:
        gaya += [("BACKGROUND", (0, 0), (-1, 0), LATAR), ("FONT", (0, 0), (-1, 0), "Helvetica-Bold", 7.5),
                 ("TEXTCOLOR", (0, 0), (-1, 0), TINTA_2), ("LINEBELOW", (0, 0), (-1, 0), 0.8, TINTA_2)]
    for c in kanan:
        gaya.append(("ALIGN", (c, 0), (c, -1), "RIGHT"))
    for r in total_baris:
        gaya += [("FONT", (0, r), (-1, r), "Helvetica-Bold", 8.5), ("LINEABOVE", (0, r), (-1, r), 0.8, TINTA),
                 ("BACKGROUND", (0, r), (-1, r), HIJAU_MUDA)]
    if zebra:
        mulai = 1 if kepala else 0
        for r in range(mulai, len(data)):
            if (r - mulai) % 2 == 1 and r not in total_baris:
                gaya.append(("BACKGROUND", (0, r), (-1, r), colors.HexColor("#FAFAFA")))
    t.setStyle(TableStyle(gaya))
    return t


def _kotak_info(pasangan, kolom=4):
    """Baris kotak label/nilai, misalnya Nomor | Tanggal | Jatuh tempo | Status."""
    sel = [[_p(l, "label"), _p(v, "nilai")] for l, v in pasangan]
    baris = []
    for i in range(0, len(sel), kolom):
        potong = sel[i:i + kolom] + [["", ""]] * (kolom - len(sel[i:i + kolom]))
        baris.append([Table([[a], [b]], style=[("LEFTPADDING", (0, 0), (-1, -1), 0),
                                                 ("TOPPADDING", (0, 0), (-1, -1), 1),
                                                 ("BOTTOMPADDING", (0, 0), (-1, -1), 1)]) if a else ""
                      for a, b in potong])
    t = Table(baris, colWidths=[ISI / kolom] * kolom)
    t.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 0.6, GARIS), ("BACKGROUND", (0, 0), (-1, -1), colors.white),
                           ("LINEBEFORE", (1, 0), (-1, -1), 0.4, GARIS), ("LINEBELOW", (0, 0), (-1, -2), 0.4, GARIS),
                           ("TOPPADDING", (0, 0), (-1, -1), 8), ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
                           ("LEFTPADDING", (0, 0), (-1, -1), 10), ("VALIGN", (0, 0), (-1, -1), "TOP")]))
    return t


def _cap_status(status):
    teks, warna = STATUS.get(status, ((status or "-").upper(), REDUP))
    t = Table([[teks]], colWidths=[46 * mm])
    t.setStyle(TableStyle([("FONT", (0, 0), (-1, -1), "Helvetica-Bold", 9), ("TEXTCOLOR", (0, 0), (-1, -1), warna),
                           ("ALIGN", (0, 0), (-1, -1), "CENTER"), ("BOX", (0, 0), (-1, -1), 1.2, warna),
                           ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5)]))
    return t


def _kepala_dokumen(judul, sub, status=None):
    kiri = [_p(judul, "judul"), Spacer(1, 3), _p(sub, "sub")]
    if status is None:
        return kiri + [Spacer(1, 10)]
    t = Table([[kiri, _cap_status(status)]], colWidths=[ISI - 48 * mm, 48 * mm])
    t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("ALIGN", (1, 0), (1, 0), "RIGHT"),
                           ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0)]))
    return [t, Spacer(1, 12)]


def _jurnal_terkait(db, ids):
    ids = [i for i in ids if i]
    if not ids:
        return []
    tanda = ",".join("?" * len(ids))
    js = db.execute(f"SELECT * FROM jurnal WHERE sumber_id IN ({tanda}) ORDER BY jurnal_id", ids).fetchall()
    if not js:
        return []
    return [_p("Jurnal terkait", "h2"), _tabel_jurnal(db, js)]


def _tabel_jurnal(db, jurnal):
    data = [["Tanggal", "No. jurnal", "Akun / keterangan", "Debit", "Kredit"]]
    total_d = total_k = 0
    for j in jurnal:
        data.append([tgl(j["tanggal"]), j["jurnal_id"], _p(j["keterangan"], "sel_b"), "", ""])
        for b in db.execute("SELECT b.*, a.nama FROM jurnal_baris b JOIN akun a ON a.kode = b.akun_kode "
                            "WHERE jurnal_id = ? ORDER BY b.id", (j["jurnal_id"],)):
            nama = f"{b['akun_kode']} {b['nama']}"
            data.append(["", "", _p(("&nbsp;" * 8 if b["kredit"] else "&nbsp;&nbsp;") + nama),
                         _angka(b["debit"]), _angka(b["kredit"])])
            total_d += b["debit"]
            total_k += b["kredit"]
    data.append(["", "", "Total", _angka(total_d), _angka(total_k)])
    return _tabel(data, [22 * mm, 27 * mm, ISI - 22 * mm - 27 * mm - 56 * mm, 28 * mm, 28 * mm],
                  kanan=(3, 4), total_baris=(len(data) - 1,), zebra=False)


# ------------------------------------------------------------------ kerangka halaman
class _Kanvas(rl_canvas.Canvas):
    """Kanvas dua tahap supaya footer bisa menulis 'Halaman x dari y'."""

    def __init__(self, *a, judul="", **kw):
        super().__init__(*a, **kw)
        self._halaman = []
        self._judul = judul

    def showPage(self):
        self._halaman.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        n = len(self._halaman)
        for keadaan in self._halaman:
            self.__dict__.update(keadaan)
            self._hiasan(n)
            super().showPage()
        super().save()

    def _hiasan(self, total):
        c = self
        atas = TINGGI - 12 * mm
        # logo: lingkaran hijau dengan tiga gelombang
        x, y, r = MARGIN + 3.2 * mm, atas - 1 * mm, 3.2 * mm
        c.setFillColor(HIJAU)
        c.circle(x, y, r, stroke=0, fill=1)
        c.setStrokeColor(TINTA)
        c.setLineCap(1)
        for dy, lw, w in ((1.1, 0.75, 2.0), (0, 0.65, 1.6), (-1.1, 0.55, 1.25)):
            p = c.beginPath()
            p.moveTo(x - w * mm, y + dy * mm - 0.2 * mm)
            p.curveTo(x - w * mm / 2, y + dy * mm + 0.35 * mm, x + w * mm / 2, y + dy * mm + 0.35 * mm,
                      x + w * mm, y + dy * mm - 0.25 * mm)
            c.setLineWidth(lw)
            c.drawPath(p, stroke=1, fill=0)
        c.setFillColor(TINTA)
        c.setFont("Helvetica-Bold", 10)
        c.drawString(MARGIN + 8.5 * mm, atas - 0.2 * mm, "Keuangan")
        c.setFont("Helvetica", 7.5)
        c.setFillColor(REDUP)
        c.drawString(MARGIN + 8.5 * mm, atas - 3.6 * mm, "Spotify · Kelompok UAS 6")
        c.drawRightString(LEBAR - MARGIN, atas - 0.2 * mm, self._judul)
        c.setStrokeColor(GARIS)
        c.setLineWidth(0.6)
        c.line(MARGIN, atas - 6 * mm, LEBAR - MARGIN, atas - 6 * mm)
        # footer
        c.line(MARGIN, 13 * mm, LEBAR - MARGIN, 13 * mm)
        c.setFont("Helvetica", 7.5)
        c.setFillColor(REDUP)
        c.drawString(MARGIN, 9 * mm, f"Dicetak {datetime.now():%d-%m-%Y %H:%M} · Kelompok 6 · "
                                     "Final Project UAS Integrasi Aplikasi Korporasi 2026")
        c.drawRightString(LEBAR - MARGIN, 9 * mm, f"Halaman {self._pageNumber} dari {total}")


def _render(judul, isi, nama_file):
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=MARGIN, rightMargin=MARGIN,
                            topMargin=24 * mm, bottomMargin=20 * mm, title=judul, author="Keuangan · Kelompok UAS 6",
                            subject="Data simulasi FP UAS IAK 2026")
    doc.build(isi, canvasmaker=lambda *a, **kw: _Kanvas(*a, judul=judul, **kw))
    buf.seek(0)
    unduh = request.args.get("lihat") != "1"
    return send_file(buf, mimetype="application/pdf", as_attachment=unduh, download_name=nama_file)


def _periode():
    p = request.args.get("periode") or current_app.config["PERIODE_DEMO"]
    return p if len(p) == 7 and p[4] == "-" else current_app.config["PERIODE_DEMO"]


def _tanggal():
    t = request.args.get("tanggal") or hari_ini()
    try:
        datetime.strptime(t, "%Y-%m-%d")
        return t
    except ValueError:
        return hari_ini()


# ------------------------------------------------------------------ isi laporan (dipakai per laporan dan rekap)
def _isi_laba_rugi(db, per):
    lr = laporan.laba_rugi(db, per)
    data = [["Kode", "Akun", "Jumlah (Rp)"], [_p("Pendapatan", "sel_b"), "", ""]]
    for a in lr["rincian"]:
        if a["jenis"] == "pendapatan":
            data.append([a["kode"], a["nama"], _angka(a["jumlah"])])
    data.append(["", "Total pendapatan", _angka(lr["pendapatan"])])
    i_tp = len(data) - 1
    data.append([_p("Beban", "sel_b"), "", ""])
    for a in lr["rincian"]:
        if a["jenis"] == "beban":
            data.append([a["kode"], a["nama"], _angka(a["jumlah"])])
    data.append(["", "Total beban", _angka(lr["total_beban"])])
    i_tb = len(data) - 1
    data.append(["", ("Laba" if lr["laba_rugi"] >= 0 else "Rugi") + f" periode {periode_nama(per)}",
                 _angka(lr["laba_rugi"])])
    return [_tabel(data, [24 * mm, ISI - 24 * mm - 42 * mm, 42 * mm], kanan=(2,),
                   total_baris=(i_tp, i_tb, len(data) - 1), zebra=False)]


def _isi_neraca_saldo(db, per):
    ns = laporan.neraca_saldo(db, per)
    data = [["Kode", "Akun", "Jenis", "Debit (Rp)", "Kredit (Rp)"]]
    for a in ns["akun"]:
        data.append([a["kode"], a["nama"], a["jenis"].capitalize(), _angka(a["debit"]), _angka(a["kredit"])])
    data.append(["", "Total", "", _angka(ns["total_debit"]), _angka(ns["total_kredit"])])
    cek = "Seimbang: total debit sama dengan total kredit." if ns["seimbang"] else "TIDAK SEIMBANG."
    return [_tabel(data, [20 * mm, ISI - 20 * mm - 26 * mm - 70 * mm, 26 * mm, 35 * mm, 35 * mm], kanan=(3, 4),
                   total_baris=(len(data) - 1,)), Spacer(1, 6),
            _p(f"Saldo kumulatif sampai akhir {periode_nama(per)}. {cek}", "kecil")]


def _isi_neraca(db, per):
    nr = laporan.neraca(db, per)

    def kolom(judul_kel, kelompok, total_nama, total):
        d = [[judul_kel, "Rp"]] + [[f"{x['kode']} {x['nama']}" if x["kode"] != "-" else x["nama"], _angka(x["jumlah"])]
                                   for x in kelompok]
        return d + [[total_nama, _angka(total)]]

    lebar = [ISI / 2 - 4 * mm - 30 * mm, 30 * mm]
    aset = kolom("Aset", nr["aset"], "Total aset", nr["total_aset"])
    kw = kolom("Kewajiban", nr["kewajiban"], "Total kewajiban", nr["total_kewajiban"])
    ek = kolom("Ekuitas", nr["ekuitas"], "Total ekuitas", nr["total_ekuitas"])
    kanan_data = kw + [["Ekuitas", ""]] + ek[1:] + [["Total kewajiban + ekuitas", _angka(nr["total_kewajiban_ekuitas"])]]
    t_kiri = _tabel(aset, lebar, kanan=(1,), total_baris=(len(aset) - 1,), zebra=False)
    t_kanan = _tabel(kanan_data, lebar, kanan=(1,),
                     total_baris=(len(kw) - 1, len(kanan_data) - 2, len(kanan_data) - 1), zebra=False)
    t_kanan.setStyle(TableStyle([("FONT", (0, len(kw)), (-1, len(kw)), "Helvetica-Bold", 7.5),
                                 ("BACKGROUND", (0, len(kw)), (-1, len(kw)), LATAR)]))
    sisi = Table([[t_kiri, t_kanan]], colWidths=[ISI / 2, ISI / 2])
    sisi.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0),
                              ("RIGHTPADDING", (0, 0), (0, 0), 8 * mm), ("RIGHTPADDING", (1, 0), (1, 0), 0)]))
    cek = "Seimbang: aset = kewajiban + ekuitas." if nr["seimbang"] else "TIDAK SEIMBANG."
    return [sisi, Spacer(1, 6), _p(f"Posisi per akhir {periode_nama(per)}. {cek}", "kecil")]


def _isi_arus_kas(db, per):
    ak = laporan.arus_kas(db, per)
    data = [["Keterangan", "Jumlah (Rp)"], ["Saldo kas awal periode", _angka(ak["saldo_awal"])],
            [_p("Kas masuk", "sel_b"), ""]]
    data += [["    " + x["nama"], _angka(x["jumlah"])] for x in ak["masuk"]] or [["    Tidak ada", "-"]]
    data.append(["Total kas masuk", _angka(ak["total_masuk"])])
    i_m = len(data) - 1
    data.append([_p("Kas keluar", "sel_b"), ""])
    data += [["    " + x["nama"], _angka(-x["jumlah"])] for x in ak["keluar"]] or [["    Tidak ada", "-"]]
    data.append(["Total kas keluar", _angka(-ak["total_keluar"])])
    i_k = len(data) - 1
    data.append(["Kenaikan (penurunan) kas bersih", _angka(ak["kenaikan_bersih"])])
    data.append(["Saldo kas akhir periode", _angka(ak["saldo_akhir"])])
    cek = "Cocok dengan saldo buku besar kas." if ak["cocok_dengan_buku_besar"] else "TIDAK cocok dengan buku besar kas."
    return [_tabel(data, [ISI - 42 * mm, 42 * mm], kanan=(1,), total_baris=(i_m, i_k, len(data) - 1), zebra=False),
            Spacer(1, 6), _p(f"Metode langsung, {periode_nama(per)}. {cek}", "kecil")]


def _isi_umur_piutang(db, tanggal):
    up = laporan.umur_piutang(db, tanggal)
    ringkas = [["Kelompok umur", "Jumlah invoice", "Nilai (Rp)"]]
    ringkas += [[k["nama"], str(k["banyak"]), _angka(k["jumlah"])] for k in up["kelompok"]]
    ringkas.append(["Total", str(up["banyak"]), _angka(up["total"])])
    isi = [_tabel(ringkas, [ISI - 35 * mm - 42 * mm, 35 * mm, 42 * mm], kanan=(1, 2), total_baris=(len(ringkas) - 1,))]
    rinci = [["Invoice", "Pelanggan", "Paket", "Jatuh tempo", "Terlambat", "Nilai (Rp)"]]
    for k in up["kelompok"]:
        for inv in k["invoice"]:
            rinci.append([inv["invoice_id"], _p(inv["nama_pelanggan"]), inv["paket_id"], tgl(inv["jatuh_tempo"]),
                          f"{inv['hari_terlambat']} hari", _angka(inv["jumlah"])])
    if len(rinci) > 1:
        isi += [_p("Rincian invoice terbuka", "h2"),
                _tabel(rinci, [30 * mm, ISI - 30 * mm - 24 * mm - 26 * mm - 22 * mm - 30 * mm, 24 * mm, 26 * mm,
                               22 * mm, 30 * mm], kanan=(4, 5))]
    isi += [Spacer(1, 6), _p(f"Tanggal acuan {tgl(tanggal)}. Hanya invoice yang belum lunas.", "kecil")]
    return isi


def _isi_buku_besar(db, kode, per=None):
    bb = laporan.buku_besar(db, kode, per)
    if bb is None:
        return None
    a = bb["akun"]
    data = [["Tanggal", "No. jurnal", "Keterangan", "Debit", "Kredit", "Saldo"]]
    for b in bb["baris"]:
        data.append([tgl(b["tanggal"]), b["jurnal_id"], _p(b["keterangan"]), _angka(b["debit"]), _angka(b["kredit"]),
                     _angka(b["saldo"])])
    if len(data) == 1:
        data.append(["", "", _p("Belum ada mutasi", "kecil"), "", "", "-"])
    data.append(["", "", "Total / saldo akhir", _angka(bb["total_debit"]), _angka(bb["total_kredit"]),
                 _angka(bb["saldo_akhir"])])
    judul = _p(f"{a['kode']} {a['nama']} <font color='#71717A' size='8'>· {a['jenis']}, saldo normal "
               f"{a['saldo_normal']}</font>", "h2")
    t = _tabel(data, [20 * mm, 26 * mm, ISI - 20 * mm - 26 * mm - 3 * 26 * mm, 26 * mm, 26 * mm, 26 * mm],
               kanan=(3, 4, 5), total_baris=(len(data) - 1,))
    return [CondPageBreak(45 * mm), judul, t]


LAPORAN = {
    "laba-rugi": ("Laporan Laba Rugi", lambda db: _isi_laba_rugi(db, _periode())),
    "neraca-saldo": ("Neraca Saldo", lambda db: _isi_neraca_saldo(db, _periode())),
    "neraca": ("Neraca", lambda db: _isi_neraca(db, _periode())),
    "arus-kas": ("Laporan Arus Kas", lambda db: _isi_arus_kas(db, _periode())),
    "umur-piutang": ("Umur Piutang", lambda db: _isi_umur_piutang(db, _tanggal())),
}


# ------------------------------------------------------------------ rute
@bp.get("/invoice/<invoice_id>")
def invoice(invoice_id):
    return pdf_invoice(invoice_id)


def pdf_invoice(invoice_id):
    """Juga dipakai API /v1/.../pdf untuk sistem lain."""
    db = get_db()
    inv = db.execute("SELECT * FROM invoice WHERE invoice_id = ?", (invoice_id,)).fetchone()
    if inv is None:
        abort(404)
    pay = db.execute("SELECT * FROM pembayaran WHERE dokumen_id = ?", (invoice_id,)).fetchone()
    isi = _kepala_dokumen("Invoice", f"{inv['invoice_id']} · tagihan langganan {periode_nama(inv['periode'])}",
                          inv["status"])
    pihak = Table([[[_p("DITERBITKAN OLEH", "label"), _p("Spotify Indonesia (simulasi)", "nilai"),
                     _p("Divisi Keuangan · Kelompok UAS 6", "teks")],
                    [_p("DITAGIHKAN KEPADA", "label"), _p(inv["nama_pelanggan"], "nilai"),
                     _p(f"Pelanggan {inv['pelanggan_id']} · Langganan {inv['langganan_id']}", "teks")]]],
                  colWidths=[ISI / 2, ISI / 2])
    pihak.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 0)]))
    isi += [pihak, Spacer(1, 12),
            _kotak_info([("NOMOR INVOICE", inv["invoice_id"]), ("TANGGAL TERBIT", tgl(inv["dibuat_pada"])),
                         ("JATUH TEMPO", tgl(inv["jatuh_tempo"])), ("REF CRM", inv["ref"])]),
            Spacer(1, 14)]
    item = [["Deskripsi", "Periode", "Qty", "Harga (Rp)", "Jumlah (Rp)"],
            [_p(f"Langganan paket {inv['paket_id']}"), periode_nama(inv["periode"]), "1", _angka(inv["jumlah"]),
             _angka(inv["jumlah"])],
            ["", "", "", "Total", _angka(inv["jumlah"])]]
    isi.append(_tabel(item, [ISI - 32 * mm - 14 * mm - 2 * 32 * mm, 32 * mm, 14 * mm, 32 * mm, 32 * mm],
                      kanan=(2, 3, 4), total_baris=(2,), zebra=False))
    isi.append(Spacer(1, 12))
    if pay:
        isi.append(_p(f"<b>Dibayar</b> {tgl(pay['tanggal'])} sebesar {rp(pay['jumlah'])} · bukti {pay['pembayaran_id']}. "
                      "Langganan diaktifkan di CRM.", "teks"))
    elif inv["status"] == "lewat_jatuh_tempo":
        isi.append(_p("<b>Lewat jatuh tempo.</b> Langganan sudah diminta ditangguhkan di CRM sampai invoice dibayar.",
                      "teks"))
    else:
        isi.append(_p(f"Mohon dibayar paling lambat {tgl(inv['jatuh_tempo'])}. Setelah dibayar, langganan "
                      "diaktifkan otomatis.", "teks"))
    isi += _jurnal_terkait(db, [invoice_id, pay["pembayaran_id"] if pay else None])
    return _render(f"Invoice {invoice_id}", isi, f"{invoice_id}.pdf")


@bp.get("/utang/<utang_id>")
def utang(utang_id):
    return pdf_utang(utang_id)


def pdf_utang(utang_id):
    """Juga dipakai API /v1/.../pdf untuk sistem lain."""
    db = get_db()
    u = db.execute("SELECT * FROM utang WHERE utang_id = ?", (utang_id,)).fetchone()
    if u is None:
        abort(404)
    info = JENIS_UTANG[u["jenis"]]
    pay = db.execute("SELECT * FROM pembayaran WHERE dokumen_id = ?", (utang_id,)).fetchone()
    judul = "Bukti Pembayaran" if pay else "Voucher Utang"
    isi = _kepala_dokumen(f"{judul} {info['judul'].replace('Utang ', '')}",
                          f"{u['utang_id']} · dikirim {info['asal']} · periode {periode_nama(u['periode'])}",
                          u["status"])
    rekening = (pay["rekening_tujuan"] if pay else None) or u["rekening_tujuan"]
    isi += [_kotak_info([(info["pihak"].upper(), u["nama_pihak"]), ("ID", u["pihak_id"]),
                         ("DITERIMA", tgl(u["dibuat_pada"])), ("DIBAYAR", tgl(u["dibayar_pada"]))]),
            Spacer(1, 10)]
    if rekening:
        isi += [_p(f"<b>Rekening tujuan:</b> {rekening}", "teks"), Spacer(1, 4)]
    if u["keterangan"]:
        isi += [_p(f"<b>Keterangan:</b> {u['keterangan']}", "teks"), Spacer(1, 4)]

    rincian = db.execute("SELECT * FROM utang_rincian WHERE utang_id = ? ORDER BY id", (utang_id,)).fetchall()
    if rincian:
        if u["jenis"] == "royalti":
            data = [["Konten", "Keterangan", "Jumlah putar", "Tarif (Rp)", "Subtotal (Rp)"]]
            data += [[r["kode"], _p(r["keterangan"]), _angka(r["jumlah_putar"]), _angka(r["tarif"]),
                      _angka(r["subtotal"])] for r in rincian]
            lebar = [24 * mm, ISI - 24 * mm - 26 * mm - 24 * mm - 32 * mm, 26 * mm, 24 * mm, 32 * mm]
            kanan = (2, 3, 4)
        else:
            data = [["Kode", "Keterangan", "Subtotal (Rp)"]]
            data += [[r["kode"], _p(r["keterangan"]), _angka(r["subtotal"])] for r in rincian]
            lebar, kanan = [30 * mm, ISI - 30 * mm - 36 * mm, 36 * mm], (2,)
        data.append([""] * (len(data[0]) - 1) + [_angka(u["jumlah"])])
        data[-1][-2] = "Total"
        isi += [_p("Rincian" + (" per divisi" if u["jenis"] == "gaji" else ""), "h2"),
                _tabel(data, lebar, kanan=kanan, total_baris=(len(data) - 1,))]
    else:
        isi += [Spacer(1, 6), _kotak_info([("TOTAL", rp(u["jumlah"]))], kolom=1)]

    pegawai = db.execute("SELECT * FROM gaji_pegawai WHERE utang_id = ? ORDER BY divisi, id_pegawai",
                         (utang_id,)).fetchall()
    if pegawai:
        data = [["ID", "Nama", "Divisi", "Gaji pokok", "Tunjangan", "Potongan", "Total"]]
        data += [[p["id_pegawai"], _p(p["nama"]), p["divisi"], _angka(p["gaji_pokok"]), _angka(p["tunjangan"]),
                  _angka(p["potongan"]), _angka(p["total"])] for p in pegawai]
        data.append(["", "Total", "", _angka(sum(p["gaji_pokok"] for p in pegawai)),
                     _angka(sum(p["tunjangan"] for p in pegawai)), _angka(sum(p["potongan"] for p in pegawai)),
                     _angka(sum(p["total"] for p in pegawai))])
        isi += [_p("Rincian per pegawai", "h2"),
                _tabel(data, [20 * mm, ISI - 20 * mm - 16 * mm - 4 * 25 * mm, 16 * mm] + [25 * mm] * 4,
                       kanan=(3, 4, 5, 6), total_baris=(len(data) - 1,))]
    if pay:
        isi += [Spacer(1, 10), _p(f"<b>Dibayar</b> {tgl(pay['tanggal'])} sebesar {rp(pay['jumlah'])} · bukti "
                                  f"{pay['pembayaran_id']} (transfer simulasi).", "teks")]
    isi += _jurnal_terkait(db, [utang_id, pay["pembayaran_id"] if pay else None])
    return _render(f"{judul} {utang_id}", isi, f"{utang_id}.pdf")


@bp.get("/slip-gaji")
def slip_gaji():
    hasil = pdf_slip_gaji(request.args.get("id_pegawai", ""), request.args.get("periode"))
    if hasil is None:
        abort(404)
    return hasil


def cari_slip(db, id_pegawai, periode=None):
    """Baris gaji_pegawai + utang penggajiannya. Tanpa periode: periode terbaru."""
    q = """SELECT g.*, u.periode, u.utang_id, u.status, u.dibayar_pada FROM gaji_pegawai g
           JOIN utang u ON u.utang_id = g.utang_id WHERE g.id_pegawai = ?"""
    args = [id_pegawai]
    if periode:
        q += " AND u.periode = ?"
        args.append(periode)
    return db.execute(q + " ORDER BY u.periode DESC LIMIT 1", args).fetchone()


def pdf_slip_gaji(id_pegawai, periode=None):
    """Slip gaji satu pegawai satu periode (dari rincian_pegawai HRM). None bila tidak ada.
    Juga dipakai API GET /v1/gaji/pdf untuk menu Gaji Saya di SCM."""
    db = get_db()
    g = cari_slip(db, id_pegawai, periode)
    if g is None:
        return None
    pay = db.execute("SELECT * FROM pembayaran WHERE dokumen_id = ?", (g["utang_id"],)).fetchone()
    isi = _kepala_dokumen("Slip Gaji", f"{g['nama'] or g['id_pegawai']} · periode {periode_nama(g['periode'])}",
                          g["status"])
    isi += [_kotak_info([("NAMA", g["nama"] or "-"), ("ID PEGAWAI", g["id_pegawai"]), ("DIVISI", g["divisi"] or "-"),
                         ("PERIODE", periode_nama(g["periode"]))]), Spacer(1, 14)]
    data = [["Komponen", "Jumlah (Rp)"],
            ["Gaji pokok", _angka(g["gaji_pokok"])],
            ["Tunjangan (termasuk bonus KPI dari HRM)", _angka(g["tunjangan"])],
            ["Potongan", _angka(-g["potongan"]) if g["potongan"] else "-"],
            ["Total diterima", _angka(g["total"])]]
    isi += [_tabel(data, [ISI - 45 * mm, 45 * mm], kanan=(1,), total_baris=(4,), zebra=False), Spacer(1, 12)]
    if pay:
        isi.append(_p(f"<b>Dibayar</b> {tgl(pay['tanggal'])} bersama penggajian {g['utang_id']} · bukti "
                      f"{pay['pembayaran_id']} (transfer simulasi).", "teks"))
    else:
        isi.append(_p(f"<b>Belum dibayar.</b> Penggajian {g['utang_id']} sudah diterima Keuangan dan menunggu "
                      "pembayaran.", "teks"))
    isi += [Spacer(1, 6), _p("Slip dibuat dari rincian_pegawai yang dikirim HRM bersama penggajian.", "kecil")]
    nama = f"slip-gaji-{g['id_pegawai']}-{g['periode']}.pdf"
    return _render(f"Slip Gaji {g['id_pegawai']} {g['periode']}", isi, nama)


@bp.get("/jurnal")
def jurnal():
    db = get_db()
    per = request.args.get("periode")
    q, args = "SELECT * FROM jurnal", []
    if per:
        q += " WHERE periode = ?"
        args.append(per)
    js = db.execute(q + " ORDER BY jurnal_id", args).fetchall()
    sub = f"Periode {periode_nama(per)}" if per else "Semua periode"
    isi = _kepala_dokumen("Jurnal Umum", f"{sub} · {len(js)} jurnal") + [_tabel_jurnal(db, js)]
    return _render("Jurnal Umum", isi, f"jurnal-umum{'-' + per if per else ''}.pdf")


@bp.get("/buku-besar")
def buku_besar():
    db = get_db()
    kode = request.args.get("akun")
    if kode:
        bagian = _isi_buku_besar(db, kode)
        if bagian is None:
            abort(404)
        isi = _kepala_dokumen("Buku Besar", f"Akun {kode} · semua mutasi") + bagian[1:]
        return _render(f"Buku Besar {kode}", isi, f"buku-besar-{kode}.pdf")
    isi = _kepala_dokumen("Buku Besar", "Semua akun · semua mutasi")
    for a in db.execute("SELECT kode FROM akun ORDER BY kode").fetchall():
        isi += _isi_buku_besar(db, a["kode"])
    return _render("Buku Besar", isi, "buku-besar.pdf")


@bp.get("/laporan/<jenis>")
def satu_laporan(jenis):
    if jenis not in LAPORAN:
        abort(404)
    judul, buat = LAPORAN[jenis]
    sub = f"Tanggal acuan {tgl(_tanggal())}" if jenis == "umur-piutang" else f"Periode {periode_nama(_periode())}"
    isi = _kepala_dokumen(judul, sub) + buat(get_db())
    akhiran = _tanggal() if jenis == "umur-piutang" else _periode()
    return _render(judul, isi, f"{jenis}-{akhiran}.pdf")


@bp.get("/rekap")
def rekap():
    """Buku keuangan lengkap satu periode: ringkasan, lima laporan, daftar dokumen, jurnal umum, dan buku besar."""
    db = get_db()
    per = _periode()
    r = laporan.ringkasan(db, per)
    isi = _kepala_dokumen("Rekap Buku Keuangan", f"Periode {periode_nama(per)} · Spotify (data simulasi)")
    isi += [_kotak_info([("SALDO KAS", rp(r["kas"])), ("PIUTANG", rp(r["piutang"])), ("UTANG", rp(r["utang"])),
                         ("LABA (RUGI)", rp(r["laba_rugi"]))]), Spacer(1, 8),
            _kotak_info([("PENDAPATAN", rp(r["pendapatan"])), ("TOTAL BEBAN", rp(r["total_beban"])),
                         ("INVOICE", str(db.execute("SELECT COUNT(*) FROM invoice").fetchone()[0])),
                         ("DOKUMEN UTANG", str(db.execute("SELECT COUNT(*) FROM utang").fetchone()[0]))]),
            Spacer(1, 12), _p("Isi", "h2")]
    bab = ["Laporan laba rugi", "Neraca", "Neraca saldo", "Laporan arus kas", "Umur piutang",
           "Daftar invoice", "Daftar utang", "Jurnal umum", "Buku besar semua akun"]
    isi.append(_tabel([[f"{i}.", b] for i, b in enumerate(bab, 1)], [10 * mm, ISI - 10 * mm], kepala=False,
                      zebra=False))

    def bagian(no, judul, konten):
        return [PageBreak(), _p(f"{no}. {judul}", "judul"), Spacer(1, 10)] + konten

    isi += bagian(1, "Laporan Laba Rugi", _isi_laba_rugi(db, per))
    isi += bagian(2, "Neraca", _isi_neraca(db, per))
    isi += bagian(3, "Neraca Saldo", _isi_neraca_saldo(db, per))
    isi += bagian(4, "Laporan Arus Kas", _isi_arus_kas(db, per))
    isi += bagian(5, "Umur Piutang", _isi_umur_piutang(db, _tanggal()))

    inv = db.execute("SELECT * FROM invoice ORDER BY invoice_id").fetchall()
    d = [["Invoice", "Pelanggan", "Paket", "Jatuh tempo", "Status", "Jumlah (Rp)"]]
    d += [[i["invoice_id"], _p(i["nama_pelanggan"]), i["paket_id"], tgl(i["jatuh_tempo"]),
           STATUS.get(i["status"], (i["status"],))[0].capitalize(), _angka(i["jumlah"])] for i in inv]
    d.append(["", "Total", "", "", "", _angka(sum(i["jumlah"] for i in inv))])
    isi += bagian(6, "Daftar Invoice", [_tabel(d, [28 * mm, ISI - 28 * mm - 22 * mm - 24 * mm - 32 * mm - 28 * mm,
                                                    22 * mm, 24 * mm, 32 * mm, 28 * mm],
                                               kanan=(5,), total_baris=(len(d) - 1,))])

    ut = db.execute("SELECT * FROM utang ORDER BY jenis, utang_id").fetchall()
    d = [["Dokumen", "Jenis", "Pihak", "Diterima", "Status", "Jumlah (Rp)"]]
    d += [[u["utang_id"], JENIS_UTANG[u["jenis"]]["judul"].replace("Utang ", ""), _p(u["nama_pihak"]),
           tgl(u["dibuat_pada"]), STATUS.get(u["status"], (u["status"],))[0].capitalize(), _angka(u["jumlah"])]
          for u in ut]
    d.append(["", "", "Total", "", "", _angka(sum(u["jumlah"] for u in ut))])
    isi += bagian(7, "Daftar Utang", [_tabel(d, [30 * mm, 20 * mm, ISI - 30 * mm - 20 * mm - 24 * mm - 32 * mm - 28 * mm,
                                                  24 * mm, 32 * mm, 28 * mm],
                                             kanan=(5,), total_baris=(len(d) - 1,))])

    js = db.execute("SELECT * FROM jurnal WHERE periode <= ? ORDER BY jurnal_id", (per,)).fetchall()
    isi += bagian(8, "Jurnal Umum", [_tabel_jurnal(db, js)])
    bb = []
    for a in db.execute("SELECT kode FROM akun ORDER BY kode").fetchall():
        bb += _isi_buku_besar(db, a["kode"], per)
    isi += bagian(9, "Buku Besar", bb[1:])
    return _render(f"Rekap Buku Keuangan {periode_nama(per)}", isi, f"rekap-buku-keuangan-{per}.pdf")
