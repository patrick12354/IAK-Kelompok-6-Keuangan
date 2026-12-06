# IAK Kelompok 6 · Modul Keuangan (Spotify)

Server **Keuangan** untuk Final Project UAS Integrasi Aplikasi Korporasi 2026, Tema Software (studi kasus Spotify, data simulasi).
Keuangan menerima tagihan dari **CRM**, utang royalti dan tagihan vendor dari **SCM**, serta penggajian dari **HRM**, lalu mencatat jurnal otomatis, membayar (simulasi), memberi tahu sistem asal, dan menyusun laporan keuangan.

Anggota: Timotius Christopher Patrick Sihombing, Andrew Devalent Caunang, Evan Nathaniel Susanto, Yesa Putra Giventta.

## Fitur

| Bagian | Isi |
|---|---|
| REST API `/v1` | Token OAuth 15 menit, invoice, royalti, penggajian, tagihan vendor, laporan, reset demo. Lihat `/ui/api-docs`. |
| Mesin jurnal | Jurnal dibuat otomatis dari pola di `keuangan/seed/keuangan.json`; jurnal tidak seimbang ditolak. Dokumen, pembayaran, dan jurnal disimpan dalam satu transaksi database. |
| Anti dobel | Pasangan (pengirim, `ref`) yang sama ditolak `409` (dijaga `UNIQUE` di database). Respons 409 invoice ikut membawa `invoice_id`. |
| Panggilan balik | Setelah bayar: `PUT /v1/langganan/{id}/status` (CRM), `PUT /v1/royalti/{id}/status` (SCM), `PUT /v1/penggajian/{id}/status` (HRM). Gagal → disimpan, ada tombol **Kirim ulang**. |
| Fitur A | Umur piutang + tombol **Cek jatuh tempo** yang menandai invoice `lewat_jatuh_tempo` dan meminta CRM menangguhkan langganan. |
| Fitur B | Buku besar, neraca saldo, neraca, arus kas (metode langsung), semuanya dihitung dari jurnal dan saling dicek silang. |
| Tampilan web `/ui` | Ringkasan, invoice, utang royalti/gaji/vendor, jurnal, buku besar, laporan, log API langsung, indikator koneksi CRM/SCM/HRM, tombol Reset data demo. |

## Menjalankan di laptop

Butuh Python 3.11+.

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

1. Salin konfigurasi lalu ganti semua secret (file `config.json` tidak ikut di-push):

   ```bash
   cp config.contoh.json config.json
   ```

2. Jalankan server Keuangan:

   ```bash
   python run.py
   ```

   Buka http://127.0.0.1:5100/ui/ . Database SQLite dibuat otomatis di `instance/keuangan.db` dan diisi 10 akun + saldo awal kas Rp2 miliar.

3. Selama kelompok lain belum siap, jalankan server tiruan (mock) di tiga terminal terpisah:

   ```bash
   python mock/mock_mitra.py --peran crm
   ```

   ```bash
   python mock/mock_mitra.py --peran scm
   ```

   ```bash
   python mock/mock_mitra.py --peran hrm
   ```

   Mock CRM di http://127.0.0.1:5101/, SCM di :5102, HRM di :5103. Masing-masing punya tombol untuk mengirim transaksi ke Keuangan dan tombol **Matikan server ini** untuk menguji Kirim ulang.

## Uji otomatis

```bash
python -m pytest -q
```

Tes memakai sistem tiruan, termasuk skenario lengkap proposal (laba rugi Rp86.990 − Rp358.093.800 = rugi Rp358.006.810, kas akhir Rp1.641.993.190), duplikat 409, validasi 400, token kedaluwarsa, mitra mati lalu Kirim ulang, dan reset demo.

## Integrasi dengan kelompok lain

- `config.json` → `klien_masuk`: secret yang **kita** buat untuk `crm`, `scm`, `hrm`, dan `demo`. Bagikan secara pribadi.
- `config.json` → `mitra`: alamat ngrok kelompok lain dan secret yang **mereka** berikan untuk `client_id` `keuangan`.
- Publikasi lewat ngrok dengan domain statis, misalnya `ngrok http --url=<domain>.ngrok-free.app 5100`. Semua panggilan keluar sudah mengirim header `ngrok-skip-browser-warning: true`.
- Sebelum gladi/demo, reset bersama lewat `POST /v1/demo/reset` (client `demo`), atau tombol **Reset data demo** di tampilan.

## Struktur

```
keuangan/
  __init__.py      create_app, pemuatan config
  db.py            skema 11 tabel SQLite, data awal, reset demo
  jurnal.py        mesin jurnal dan penomoran (INV-2026-0001, PAY-..., JRN-...)
  layanan.py       aturan bisnis: validasi, invoice, utang, pembayaran, jatuh tempo
  laporan.py       laba rugi, neraca saldo, neraca, arus kas, umur piutang, buku besar
  klien_keluar.py  client ke CRM/SCM/HRM: token per mitra, timeout 5 detik, antrean Kirim ulang, log
  api.py           /oauth/token dan /v1/... + log panggilan masuk
  ui.py            halaman /ui dan aksi tombol /ui/api/...
  templates/, static/
  seed/keuangan.json
mock/mock_mitra.py  server tiruan CRM/SCM/HRM
tests/              pytest
run.py              titik masuk server (port 5100)
```
