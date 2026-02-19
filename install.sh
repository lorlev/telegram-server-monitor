#!/usr/bin/env bash
set -euo pipefail

APP_DIR="${1:-/datastore/bot}"

sudo apt update
sudo apt install -y python3-full python3-venv

sudo mkdir -p "$APP_DIR"
sudo mkdir -p "$APP_DIR/logs"

cd "$APP_DIR"

if [ ! -d "venv" ]; then
  python3 -m venv venv
fi

source venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt

echo "Installed. Copy .env.example to .env and edit it:"
echo "  cp .env.example .env"
echo "Then test:"
echo "  $APP_DIR/venv/bin/python $APP_DIR/monitor.py"
