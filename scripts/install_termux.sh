#!/data/data/com.termux/files/usr/bin/bash
set -euo pipefail

APP_DIR="$HOME/F-TRADE"
BOOT_DIR="$HOME/.termux/boot"
BOOT_SCRIPT="$BOOT_DIR/start-f-trade"
LOG_FILE="$HOME/ftrade-termux.log"

echo "[F-TRADE] Termux kurulumu basliyor..."

pkg update -y
pkg install -y git python

if [ -d "$APP_DIR/.git" ]; then
  echo "[F-TRADE] Mevcut depo guncelleniyor..."
  git -C "$APP_DIR" pull --ff-only
else
  if [ -e "$APP_DIR" ]; then
    echo "[HATA] $APP_DIR mevcut ama Git deposu degil. Dosyalara dokunmadim."
    exit 1
  fi
  git clone https://github.com/FatihKoc81/F-TRADE.git "$APP_DIR"
fi

cd "$APP_DIR"
python -m venv .venv
. .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt

mkdir -p "$BOOT_DIR"
cat > "$BOOT_SCRIPT" <<'BOOT'
#!/data/data/com.termux/files/usr/bin/bash
set -e
APP_DIR="$HOME/F-TRADE"
LOG_FILE="$HOME/ftrade-termux.log"

# Wake lock is optional; it is available after installing Termux:API
# and its matching Android companion app.
if command -v termux-wake-lock >/dev/null 2>&1; then
  termux-wake-lock || true
fi

cd "$APP_DIR"
if [ -x "$APP_DIR/.venv/bin/uvicorn" ]; then
  if ! pgrep -f "uvicorn app.main:app --host 127.0.0.1 --port 8000" >/dev/null 2>&1; then
    nohup "$APP_DIR/.venv/bin/uvicorn" app.main:app --host 127.0.0.1 --port 8000 >> "$LOG_FILE" 2>&1 &
  fi
fi
BOOT
chmod 700 "$BOOT_SCRIPT"

echo
echo "[TAMAM] Kurulum ve otomatik acilis betigi hazir."
echo "Sunucuyu simdi baslatmak icin:"
echo "  cd ~/F-TRADE && .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000"
echo
echo "Saglik kontrolu:"
echo "  curl http://127.0.0.1:8000/health"
echo
echo "Not: Paper motoru mevcut kayitli acik/kapali tercihini korur; bu kurulum gercek emir gondermez."
