# Lightweight Python Server Monitor

A lightweight monitoring script for:

- systemd services
- multiple HTTP endpoints (JSON health or simple 200 check)
- multiple WebSocket endpoints
- disk usage
- CPU load
- RAM and swap usage
- sustained high IOPS
- Telegram alert notifications

All configuration is handled via a `.env` file.

## Repository files

- `monitor.py` main script
- `.env.example` example configuration
- `requirements.txt` Python dependencies
- `Dockerfile` container build
- `docker-compose.yml` container run example
- `systemd/monitor-bot.service` optional systemd unit to run the monitor every minute
- `.gitignore`

## Install on Ubuntu or Debian

### 1. Install Python

```bash
apt update
apt install -y python3-full python3-venv
```

### 2. Create venv

```bash
cd /datastore/bot
python3 -m venv venv
source venv/bin/activate
```

### 3. Install dependencies

```bash
pip install -r requirements.txt
python -c "import psutil, requests; print('OK')"
```

### 4. Configure

```bash
cp .env.example .env
nano .env
```

### 5. Create logs folder

```bash
mkdir -p /datastore/bot/logs
```

### 6. Run manually

```bash
/datastore/bot/venv/bin/python /datastore/bot/monitor.py
```

## Run via cron

Edit crontab:

```bash
crontab -e
```

Add:

```bash
* * * * * /datastore/bot/venv/bin/python /datastore/bot/monitor.py >> /datastore/bot/logs/monitor.log 2>&1
```

## Silence mode

Disable alerts:

```bash
sudo touch /etc/monitor.silence
```

Enable alerts:

```bash
sudo rm /etc/monitor.silence
```

## HTTP check types

Two modes:

- `json` expects status ok and db ok in JSON response
- `status` only checks HTTP 200

You can configure HTTP sites in two ways.

### Option A unified list

```env
HTTP_SITES=json|https://site1/health,status|https://site2
```

### Option B split lists

```env
HTTP_SITES_JSON=https://site1/health
HTTP_SITES_STATUS=https://site2
```

## Docker

Build:

```bash
docker build -t monitor-bot:latest .
```

Run with your local `.env` file:

```bash
docker run --rm --env-file ./.env monitor-bot:latest
```

For a cron-like schedule in Docker, use the docker compose file with a loop.

## docker-compose

```bash
docker compose up -d
docker compose logs -f
```

## systemd runner for the monitor

If you prefer systemd instead of cron, copy the provided unit:

```bash
sudo mkdir -p /etc/systemd/system
sudo cp systemd/monitor-bot.service /etc/systemd/system/monitor-bot.service
sudo systemctl daemon-reload
sudo systemctl enable --now monitor-bot.service
```

Logs:

```bash
journalctl -u monitor-bot -f
```

## Security notes

- never commit `.env`
- keep Telegram token private
- consider setting `WS_INSECURE_TLS=false` if you use valid certificates
