#!/data/data/com.termux/files/usr/bin/bash
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$PROJECT_DIR"

if ! command -v python >/dev/null 2>&1; then
  echo "Python bulunamadı. Termux: pkg install python"
  exit 1
fi

if [ ! -x ".venv/bin/uvicorn" ]; then
  python -m venv .venv
fi

.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements.txt

# Eski F-TRADE sunucusunu kapat; başka uygulamalara dokunma.
pkill -f '[u]vicorn app.main:app' 2>/dev/null || true

# Önce Python dosyalarının sözdizimini doğrula.
.venv/bin/python -m py_compile app/main.py app/paper.py app/brain.py app/market.py

nohup .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000 > ftrade.log 2>&1 < /dev/null &
SERVER_PID=$!

for attempt in $(seq 1 15); do
  if curl --fail --silent --max-time 2 http://127.0.0.1:8000/health >/dev/null; then
    echo "F-TRADE sunucusu çalışıyor. PID: $SERVER_PID"
    echo "Uygulamayı açabilirsin."
    exit 0
  fi
  sleep 1
done

echo "F-TRADE başlatılamadı. Son hata kayıtları:"
tail -n 80 ftrade.log
exit 1
