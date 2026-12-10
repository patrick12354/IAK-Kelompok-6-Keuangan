# IAK Kelompok 6 · Modul Keuangan (Spotify)

Server **Keuangan** untuk Final Project UAS Integrasi Aplikasi Korporasi 2026, Tema Software, dengan studi kasus Spotify dan data simulasi.

Anggota: Timotius Christopher Patrick Sihombing, Andrew Devalent Caunang, Evan Nathaniel Susanto, Yesa Putra Giventta.

## Peran Keuangan di antara empat sistem

Spotify dalam proyek ini dipecah menjadi empat sistem yang dibuat empat kelompok berbeda dan saling memanggil lewat REST API: **CRM**, **SCM**, **HRM**, dan **Keuangan**. Keuangan adalah tempat semua uang dicatat. Sistem lain mengirim kejadian bisnisnya ke sini; Keuangan mengubahnya menjadi jurnal, membayar (simulasi), lalu memberi tahu sistem asal.

| Dari | Yang dikirim ke Keuangan | Yang dilakukan Keuangan | Panggilan balik |
|---|---|---|---|
| CRM | Tagihan langganan pelanggan (`POST /v1/invoice`) | Membuat invoice dan piutang, mencatat pendapatan | `PUT /v1/langganan/{id}/status` saat lunas atau lewat jatuh tempo |
| SCM | Royalti label/pemasok (`POST /v1/royalti`), biaya lisensi hasil negosiasi kontrak (`POST /v1/pembelian-lisensi`), dan tagihan vendor CDN (`POST /v1/tagihan-vendor`). SCM juga membaca slip gaji pegawai (`GET /v1/gaji?id_pegawai=`) | Mencatat utang dan beban; saat bayar memakai rekening pemasok yang dikirim SCM | `PUT /v1/royalti/{id}/status`, `PUT /v1/pembelian-lisensi/{id}/status` |
| HRM | Penggajian bulanan per divisi, opsional dengan rincian per pegawai (`POST /v1/penggajian`) | Mencatat utang dan beban gaji; rincian per pegawai bisa dibaca SCM | `PUT /v1/penggajian/{id}/status` |
| Siapa saja | Permintaan laporan (`GET /v1/laporan/...`) | Laba rugi, neraca, arus kas, umur piutang | – |

Alur penggajian dengan HRM (Kelompok 10), sebagai contoh:

1. HRM menghitung gaji, minta token ke Keuangan, lalu mengirim `GAJI-2026-12`.
2. Keuangan menjawab `201` dan menyimpannya sebagai utang gaji *menunggu bayar* (kiriman ulang dengan ref sama dijawab `409`).
3. Petugas keuangan menekan **Bayar**. Kas berkurang, jurnal tercatat, lalu Keuangan memanggil HRM agar statusnya berubah menjadi *dibayar*.
4. HRM bisa mencocokkan total gajinya dengan `beban.gaji` di laporan laba rugi Keuangan.

## Fitur

| Bagian | Isi |
|---|---|
| REST API `/v1` | Token OAuth (client credentials, 15 menit) atau token tetap untuk SCM (`Authorization: Bearer <secret>` / `X-API-Key`), invoice, royalti, pembelian lisensi, gaji per pegawai, penggajian, tagihan vendor, laporan, health, reset demo. Dokumentasi lengkap ada di halaman `/ui/api-docs`. |
| Hak akses per client | Tiap endpoint hanya boleh dipanggil client yang berhak, misalnya `/v1/penggajian` hanya `hrm` dan `/v1/invoice` hanya `crm`. |
| Mesin jurnal | Jurnal dibuat otomatis dari pola di `keuangan/seed/keuangan.json`. Jurnal yang tidak seimbang ditolak. Dokumen, pembayaran, dan jurnal disimpan dalam satu transaksi database. |
| Anti dobel | Pasangan (pengirim, `ref`) yang sama ditolak `409`, dijaga `UNIQUE` di database, sehingga tombol kirim ulang di sistem lain aman. |
| Tahan gangguan | Kalau sistem lain mati saat dipanggil balik, transaksi tetap tersimpan, panggilannya masuk antrean, dan ada tombol **Kirim ulang**. |
| Fitur A · Umur piutang | Tombol **Cek jatuh tempo** menandai invoice yang terlambat dan meminta CRM menangguhkan langganannya. |
| Fitur B · Laporan | Buku besar, neraca saldo, neraca, dan arus kas metode langsung, semuanya dihitung dari jurnal dan saling dicek silang. |
| Unduh PDF | Invoice, voucher/bukti bayar utang (royalti, lisensi, gaji per pegawai, vendor), jurnal umum, buku besar, lima laporan, dan **rekap buku keuangan** satu periode (ringkasan, laporan, daftar dokumen, jurnal, buku besar). Tombolnya ada di pojok kanan atas tiap halaman; dibuat di server dengan `reportlab`. Sistem lain juga bisa mengunduh PDF dokumennya sendiri lewat API: `GET /v1/invoice/{id}/pdf` (CRM), `/v1/royalti/{id}/pdf`, `/v1/pembelian-lisensi/{id}/pdf`, `/v1/tagihan-vendor/{id}/pdf` (SCM), `/v1/penggajian/{id}/pdf` (HRM), dan slip gaji pribadi `GET /v1/gaji/pdf?id_pegawai=&periode=` (SCM, HRM) untuk menu Gaji Saya. |
| Login `/login` | Tampilan web dikunci login (default `admin` / `admin123`, bisa diganti di `login` pada `config.json`). API `/v1` tetap memakai token, tidak butuh login. |
| Tampilan web `/ui` | Ringkasan, invoice, utang royalti/gaji/vendor, jurnal, buku besar, laporan, log API langsung, lampu koneksi CRM/SCM/HRM, dan reset data demo. |
| Server tiruan | `mock/mock_mitra.py` meniru CRM, SCM, atau HRM selama kelompok lain belum siap, lengkap dengan tombol untuk mematikannya. |

## Akuntansi

Bagan akun berisi 12 akun (kas, piutang, utang royalti/gaji/vendor/lisensi, modal, pendapatan langganan, beban royalti/gaji/CDN/lisensi) dengan saldo awal kas Rp2 miliar. Pencatatan memakai basis akrual: beban diakui saat tagihan diterima, kas berubah saat dibayar.

Skenario lengkap di proposal menghasilkan pendapatan Rp86.990, beban Rp358.093.800, rugi Rp358.006.810, dan kas akhir Rp1.641.993.190. Angka ini juga diperiksa di uji otomatis.

## Teknologi

- Python 3 dan Flask, dengan blueprint terpisah untuk API dan tampilan.
- SQLite dengan mode WAL; transaksi `BEGIN IMMEDIATE` mencegah pembayaran ganda.
- `reportlab` untuk membuat PDF di server.
- `requests` untuk memanggil sistem lain: token disimpan per sistem, diminta ulang saat `401`, timeout 5 detik, dan header `ngrok-skip-browser-warning`.
- Tampilan Jinja dengan CSS dan JavaScript buatan sendiri, bergaya Spotify.
- `pytest` untuk 21 uji otomatis, termasuk sistem lain yang mati lalu dikirim ulang.
- ngrok untuk membuka server ke kelompok lain.

## Struktur

```
keuangan/
  __init__.py      create_app, pemuatan config
  db.py            skema 12 tabel SQLite, data awal, migrasi, reset demo
  jurnal.py        mesin jurnal dan penomoran (INV-2026-0001, PAY-..., JRN-...)
  layanan.py       aturan bisnis: validasi, invoice, utang, pembayaran, jatuh tempo
  laporan.py       laba rugi, neraca saldo, neraca, arus kas, umur piutang, buku besar
  klien_keluar.py  client ke CRM/SCM/HRM: token, timeout, antrean kirim ulang, log
  api.py           /oauth/token dan /v1/... + log panggilan masuk
  ui.py            halaman /ui dan aksi tombol /ui/api/...
  pdf.py           unduh PDF /ui/pdf/... (invoice, utang, jurnal, buku besar, laporan, rekap)
  auth.py          login tampilan web
  templates/, static/
  seed/keuangan.json
mock/mock_mitra.py   server tiruan CRM/SCM/HRM
skrip/setup.py       pengisian config.json dan ringkasan status
tests/               pytest
Nyalakan.command     menyalakan server, ngrok, dan server tiruan
Matikan.command      mematikan semuanya
run.py               titik masuk server (port 5100), sekalian menyalakan ngrok (NGROK=0 untuk mematikan)
```

Alamat sistem lain dan semua secret disimpan di `config.json`, yang tidak ikut di-push.
