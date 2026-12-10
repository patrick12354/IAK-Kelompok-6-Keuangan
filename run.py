"""Jalankan server Keuangan, sekalian ngrok.

    python run.py                 -> http://127.0.0.1:5100  (tampilan: /ui/) + ngrok
    NGROK=0 python run.py         -> tanpa ngrok
    PORT=8000 python run.py       -> port lain

ngrok memakai domain di config.json (_setup.ngrok_domain); kosong = alamat acak.
ngrok ikut mati saat server dihentikan (Ctrl+C). Log ngrok: instance/run/ngrok.log.

Port 5000 sengaja tidak dipakai karena di macOS sudah dipakai AirPlay Receiver.
"""
import atexit
import json
import os
import shutil
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from keuangan import create_app

ROOT = Path(__file__).resolve().parent
app = create_app()


def _tunnel_aktif():
    """Alamat https ngrok yang sedang jalan di laptop ini, atau None."""
    try:
        with urllib.request.urlopen("http://127.0.0.1:4040/api/tunnels", timeout=1) as r:
            for t in json.load(r).get("tunnels", []):
                if t.get("public_url", "").startswith("https://"):
                    return t["public_url"]
    except Exception:
        pass
    return None


def nyalakan_ngrok(port):
    if os.environ.get("NGROK") == "0":
        return
    if not shutil.which("ngrok"):
        print("ngrok tidak ditemukan, server jalan tanpa ngrok.")
        return
    sudah = _tunnel_aktif()
    if sudah:
        print(f"ngrok sudah jalan: {sudah}")
        return

    domain = ""
    try:
        cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
        domain = cfg.get("_setup", {}).get("ngrok_domain", "")
    except (OSError, ValueError):
        pass

    perintah = ["ngrok", "http", str(port), "--log=stdout"]
    if domain:
        perintah.append(f"--url={domain}")
    log = ROOT / "instance" / "run" / "ngrok.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    proses = subprocess.Popen(perintah, stdout=log.open("w"), stderr=subprocess.STDOUT)
    atexit.register(proses.terminate)
    # Ctrl+C sudah menjalankan atexit; SIGTERM (kill) belum, jadi diubah jadi keluar normal.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))

    for _ in range(20):
        alamat = _tunnel_aktif()
        if alamat:
            print(f"Alamat publik (ngrok): {alamat}")
            return
        if proses.poll() is not None:
            break
        time.sleep(0.5)
    print(f"ngrok gagal menyala, lihat {log.relative_to(ROOT)}. "
          "Penyebab umum: ngrok domain yang sama masih jalan di laptop lain.")


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5100))
    debug = os.environ.get("DEBUG") == "1"
    # Dengan DEBUG=1 Flask menjalankan proses anak (reloader); ngrok cukup dari proses induk.
    if not os.environ.get("WERKZEUG_RUN_MAIN"):
        nyalakan_ngrok(port)
    print(f"Server Keuangan: http://127.0.0.1:{port}/ui/")
    app.run(host="0.0.0.0", port=port, debug=debug, threaded=True)
