#!/bin/bash
# Double-click untuk menyalakan server Keuangan + ngrok (+ mock bila perlu).
cd "$(dirname "$0")" || exit 1
RUN="instance/run"
TEBAL=$'\033[1m'; MERAH=$'\033[31m'; HIJAU=$'\033[32m'; ABU=$'\033[90m'; RESET=$'\033[0m'

selesai() { echo; read -n 1 -s -r -p "${ABU}Tekan tombol apa saja untuk menutup jendela ini...${RESET}"; echo; exit "${1:-0}"; }
gagal() { echo "${MERAH}✗ $1${RESET}"; selesai 1; }

clear 2>/dev/null
echo "${TEBAL}IAK Kelompok 6 · Server Keuangan${RESET}"
echo "${ABU}Menyalakan server Keuangan, ngrok, dan server tiruan bila perlu.${RESET}"

# 1. Python + paket
command -v python3 >/dev/null || gagal "Python 3 belum terpasang. Pasang dari python.org lalu coba lagi."
if [ ! -x .venv/bin/python ]; then
  echo; echo "Menyiapkan lingkungan Python (sekali saja)..."
  python3 -m venv .venv || gagal "Gagal membuat .venv"
fi
PY=".venv/bin/python"
"$PY" -c "import flask, requests, reportlab" 2>/dev/null || {
  echo "Memasang paket..."; "$PY" -m pip install -q -r requirements.txt || gagal "Gagal memasang paket"; }

# 2. ngrok
if ! command -v ngrok >/dev/null; then
  if command -v brew >/dev/null; then
    echo "Memasang ngrok lewat Homebrew..."; brew install ngrok || gagal "Gagal memasang ngrok"
  else
    gagal "ngrok belum terpasang. Unduh dari https://ngrok.com/download lalu coba lagi."
  fi
fi
CFG_NGROK=$(ngrok config check 2>&1 | grep -o '/.*\.yml')
if [ -z "$CFG_NGROK" ] || ! grep -q authtoken "$CFG_NGROK" 2>/dev/null; then
  echo; echo "${TEBAL}ngrok belum punya authtoken.${RESET} Ambil di https://dashboard.ngrok.com/get-started/your-authtoken"
  read -r -p "  Authtoken ngrok: " TOKEN
  [ -n "$TOKEN" ] || gagal "Authtoken kosong"
  ngrok config add-authtoken "$TOKEN" >/dev/null || gagal "Authtoken ditolak ngrok"
fi

# 3. Tanya URL + secret, tulis config.json
"$PY" skrip/setup.py atur || gagal "Pengisian konfigurasi dibatalkan"

# 4. Matikan sisa proses lama, lalu nyalakan
bash ./Matikan.command --diam
mkdir -p "$RUN"

jalankan() { # nama, perintah...
  local nama=$1; shift
  nohup "$@" > "$RUN/$nama.log" 2>&1 &
  echo $! > "$RUN/$nama.pid"
}

echo; echo "Menyalakan server..."
jalankan server env NGROK=0 "$PY" run.py
for peran in $(cat "$RUN/mock" 2>/dev/null); do
  SECRET_MOCK=$("$PY" -c "import json,sys; print(json.load(open('config.json'))['klien_masuk'][sys.argv[1]])" "$peran")
  jalankan "mock-$peran" "$PY" mock/mock_mitra.py --peran "$peran" --secret "$SECRET_MOCK"
  echo "  ${ABU}server tiruan $peran menyala${RESET}"
done

for _ in $(seq 1 30); do
  curl -s -o /dev/null "http://127.0.0.1:5100/v1/health" && break; sleep 0.3
done
curl -s -o /dev/null "http://127.0.0.1:5100/v1/health" || { tail -n 15 "$RUN/server.log"; gagal "Server Keuangan tidak menyala (log di $RUN/server.log)"; }

DOMAIN=$(cat "$RUN/ngrok_domain" 2>/dev/null)
if [ -n "$DOMAIN" ]; then
  jalankan ngrok ngrok http 5100 --url="$DOMAIN" --log=stdout
else
  jalankan ngrok ngrok http 5100 --log=stdout
fi
for _ in $(seq 1 30); do
  curl -s "http://127.0.0.1:4040/api/tunnels" | grep -q public_url && break
  kill -0 "$(cat "$RUN/ngrok.pid")" 2>/dev/null || break
  sleep 0.5
done
if ! curl -s "http://127.0.0.1:4040/api/tunnels" | grep -q public_url; then
  echo "${MERAH}ngrok gagal menyala:${RESET}"
  grep -Eo 'err="[^"]*"|ERR_NGROK_[0-9]+' "$RUN/ngrok.log" | tail -n 3
  echo "${ABU}Penyebab umum: ngrok masih jalan di laptop lain dengan akun yang sama, atau domain salah.${RESET}"
fi

"$PY" skrip/setup.py ringkas
open "http://127.0.0.1:5100/ui/"
echo "${HIJAU}Semua berjalan di latar belakang. Jendela ini boleh ditutup.${RESET}"
selesai 0
