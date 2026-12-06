"""Jalankan server Keuangan.

    python run.py                 -> http://127.0.0.1:5100  (tampilan: /ui/)
    PORT=8000 python run.py       -> port lain

Port 5000 sengaja tidak dipakai karena di macOS sudah dipakai AirPlay Receiver.
"""
import os

from keuangan import create_app

app = create_app()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5100))
    print(f"Server Keuangan: http://127.0.0.1:{port}/ui/")
    app.run(host="0.0.0.0", port=port, debug=os.environ.get("DEBUG") == "1", threaded=True)
