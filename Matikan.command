#!/bin/bash
# Double-click untuk mematikan server Keuangan, ngrok, dan server tiruan.
cd "$(dirname "$0")" || exit 1
RUN="instance/run"
DIAM=0; [ "$1" = "--diam" ] && DIAM=1
mati=0

for f in "$RUN"/*.pid; do
  [ -e "$f" ] || continue
  pid=$(cat "$f")
  if kill "$pid" 2>/dev/null; then mati=$((mati + 1)); fi
  rm -f "$f"
done

# Cadangan: proses yang masih memegang port Keuangan / mock, dan ngrok untuk port 5100.
for port in 5100 5101 5102 5103; do
  for pid in $(lsof -ti "tcp:$port" -sTCP:LISTEN 2>/dev/null); do
    kill "$pid" 2>/dev/null && mati=$((mati + 1))
  done
done
pkill -f "ngrok http 5100" 2>/dev/null && mati=$((mati + 1))
sleep 0.5

if [ $DIAM -eq 0 ]; then
  if [ $mati -gt 0 ]; then
    echo $'\033[32m✓ Server Keuangan, ngrok, dan server tiruan sudah dimatikan.\033[0m'
  else
    echo "Tidak ada yang sedang berjalan."
  fi
  echo; read -n 1 -s -r -p $'\033[90mTekan tombol apa saja untuk menutup jendela ini...\033[0m'; echo
fi
