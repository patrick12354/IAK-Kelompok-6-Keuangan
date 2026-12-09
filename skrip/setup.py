"""Pembantu Nyalakan.command / Matikan.command.

    python skrip/setup.py atur     -> tanya URL + secret kelompok lain, tulis config.json
    python skrip/setup.py ringkas  -> tampilkan alamat publik, secret untuk dibagikan, status koneksi

File di instance/run/ (tidak di-push) dipakai untuk bertukar info dengan skrip shell:
    mock          peran mock lokal yang perlu dinyalakan (mis. "crm scm")
    ngrok_domain  domain statis ngrok (kosong = alamat acak)
"""
import json
import secrets
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "config.json"
CONTOH = ROOT / "config.contoh.json"
RUN = ROOT / "instance" / "run"
PORT = 5100
PORT_MOCK = {"crm": 5101, "scm": 5102, "hrm": 5103}
NAMA = {"crm": "CRM", "scm": "SCM", "hrm": "HRM"}
SECRET_MOCK = "dev-secret-keuangan"

TEBAL, HIJAU, MERAH, ABU, KUNING, RESET = "\033[1m", "\033[32m", "\033[31m", "\033[90m", "\033[33m", "\033[0m"


def muat():
    sumber = CONFIG if CONFIG.exists() else CONTOH
    return json.loads(sumber.read_text(encoding="utf-8"))


def tanya(label, bawaan="", wajib=False, contoh=""):
    petunjuk = f" {ABU}[{bawaan}]{RESET}" if bawaan else (f" {ABU}(contoh: {contoh}){RESET}" if contoh else "")
    while True:
        try:
            isi = input(f"  {label}{petunjuk}: ").strip()
        except EOFError:
            isi = ""
        isi = isi or bawaan
        if isi or not wajib:
            return isi
        print(f"  {MERAH}Wajib diisi.{RESET}")


def rapikan_url(url):
    url = url.strip().rstrip("/")
    if url and "://" not in url:
        url = "https://" + url
    return url


def adalah_mock(peran, m):
    return m.get("base_url", "").rstrip("/") == f"http://127.0.0.1:{PORT_MOCK[peran]}"


def atur():
    cfg = muat()
    setup = cfg.get("_setup", {})
    print(f"\n{TEBAL}1. Alamat ngrok Keuangan (kita){RESET}")
    print(f"  {ABU}Domain statis gratis ada di dashboard.ngrok.com > Domains. Kosongkan untuk alamat acak.{RESET}")
    domain = tanya("Domain ngrok", setup.get("ngrok_domain", ""), contoh="keuangan-kel6.ngrok-free.app")
    domain = domain.replace("https://", "").replace("http://", "").strip("/")

    print(f"\n{TEBAL}2. Server kelompok lain{RESET}")
    print(f"  {ABU}Isi alamat ngrok tiap kelompok. Ketik 'mock' kalau kelompok itu belum siap (pakai server tiruan).")
    print(f"  Tekan Enter untuk memakai nilai di dalam kurung.{RESET}")
    mitra = cfg.setdefault("mitra", {})
    mock = []
    for peran in ("crm", "scm", "hrm"):
        m = mitra.get(peran, {})
        bawaan = "mock" if not m or adalah_mock(peran, m) else m["base_url"]
        print(f"\n  {TEBAL}{NAMA[peran]}{RESET}")
        url = tanya("URL", bawaan, wajib=True)
        if url.lower() == "mock":
            mitra[peran] = {"base_url": f"http://127.0.0.1:{PORT_MOCK[peran]}", "client_secret": SECRET_MOCK}
            if peran == "scm":
                mitra[peran]["auth"] = "token"
            mock.append(peran)
            continue
        lama = m.get("client_secret", "")
        lama = "" if lama == SECRET_MOCK else lama
        if peran == "scm":  # SCM tidak memakai OAuth, hanya token tetap SCM_API_TOKEN
            secret = tanya("Token API dari SCM (nilai SCM_API_TOKEN di .env SCM)", lama, wajib=True)
            mitra[peran] = {"base_url": rapikan_url(url), "client_secret": secret, "auth": "token"}
            continue
        secret = tanya(f"Secret dari {NAMA[peran]} untuk client_id 'keuangan'", lama, wajib=True)
        mitra[peran] = {"base_url": rapikan_url(url), "client_secret": secret}

    # Secret yang kita berikan ke kelompok lain: dibuat acak sekali, lalu dipakai terus.
    masuk = cfg.setdefault("klien_masuk", {})
    for k in ("crm", "scm", "hrm", "demo"):
        if not masuk.get(k) or str(masuk[k]).startswith("dev-secret"):
            masuk[k] = secrets.token_urlsafe(24)

    cfg["_setup"] = {"ngrok_domain": domain}
    cfg.setdefault("_catatan", "Dibuat oleh Nyalakan.command. Jangan di-push (ada di .gitignore).")
    CONFIG.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    RUN.mkdir(parents=True, exist_ok=True)
    (RUN / "mock").write_text(" ".join(mock), encoding="utf-8")
    (RUN / "ngrok_domain").write_text(domain, encoding="utf-8")
    print(f"\n  {HIJAU}config.json tersimpan.{RESET}")


def _get(url, timeout=3):
    req = urllib.request.Request(url, headers={"ngrok-skip-browser-warning": "true"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, b""
    except Exception:
        return None, b""


def alamat_publik():
    kode, isi = _get("http://127.0.0.1:4040/api/tunnels")
    if kode != 200:
        return None
    for t in json.loads(isi).get("tunnels", []):
        if t.get("public_url", "").startswith("https://"):
            return t["public_url"]
    return None


def ringkas():
    cfg = muat()
    publik = alamat_publik()
    garis = "─" * 64
    print(f"\n{garis}\n{TEBAL}  Server Keuangan sudah jalan{RESET}\n{garis}")
    print(f"  Tampilan      http://127.0.0.1:{PORT}/ui/")
    if publik:
        ok = _get(publik + "/v1/health", 8)[0] == 200
        tanda = f"{HIJAU}●{RESET}" if ok else f"{KUNING}●{RESET}"
        print(f"  Alamat publik {tanda} {TEBAL}{publik}{RESET}")
    else:
        print(f"  Alamat publik {MERAH}● ngrok belum jalan, lihat instance/run/ngrok.log{RESET}")

    print(f"\n{TEBAL}  Bagikan ke kelompok lain (secara pribadi){RESET}")
    print(f"  {ABU}Alamat publik di atas + client_id dan secret masing-masing:{RESET}")
    for k in ("crm", "scm", "hrm", "demo"):
        print(f"    {k:<5} {cfg['klien_masuk'].get(k, '-')}")
    print(f"  {ABU}SCM: isi secret scm sebagai KEUANGAN_API_TOKEN di .env SCM (dipakai langsung sebagai Bearer).{RESET}")

    print(f"\n{TEBAL}  Koneksi ke kelompok lain{RESET}")
    for peran in ("crm", "scm", "hrm"):
        m = cfg["mitra"][peran]
        ok = _get(m["base_url"].rstrip("/") + "/v1/health")[0] == 200
        tanda = f"{HIJAU}● terhubung{RESET}" if ok else f"{MERAH}● belum terhubung{RESET}"
        jenis = " (mock lokal)" if adalah_mock(peran, m) else ""
        print(f"    {NAMA[peran]:<4} {tanda}  {ABU}{m['base_url']}{jenis}{RESET}")
    print(f"{garis}\n  Untuk mematikan semuanya: double-click {TEBAL}Matikan.command{RESET}\n{garis}\n")


if __name__ == "__main__":
    {"atur": atur, "ringkas": ringkas}[sys.argv[1] if len(sys.argv) > 1 else "atur"]()
