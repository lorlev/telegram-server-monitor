#!/usr/bin/env python3

import subprocess
import psutil
import requests
import json
import time
import os
import socket
import ssl
import logging
from websocket import create_connection
from urllib.parse import urlparse

try:
	from dotenv import load_dotenv
except Exception:
	load_dotenv = None

STATE_FILE_DEFAULT = "/var/tmp/monitor_state.json"
SILENCE_FILE_DEFAULT = "/etc/monitor.silence"


def _load_env():
	if load_dotenv:
		script_dir = os.path.dirname(os.path.abspath(__file__))
		load_dotenv(os.path.join(script_dir, ".env"), override=False)
		load_dotenv(override=False)


def _env(name, default=None):
	v = os.getenv(name)
	return v if v not in (None, "") else default


def _env_int(name, default):
	v = _env(name)
	if v is None:
		return default
	try:
		return int(v)
	except Exception:
		return default


def _env_float(name, default):
	v = _env(name)
	if v is None:
		return default
	try:
		return float(v)
	except Exception:
		return default


def _env_bool(name, default=False):
	v = _env(name)
	if v is None:
		return default
	return str(v).strip().lower() in ("1", "true", "yes", "y", "on")


def _split_csv(value):
	if not value:
		return []
	parts = [p.strip() for p in value.split(",")]
	return [p for p in parts if p]


def setup_logging(debug, log_dir):
	os.makedirs(log_dir, exist_ok=True)

	log_file = os.path.join(log_dir, "monitor.log")
	debug_file = os.path.join(log_dir, "monitor-debug.log")

	level = logging.DEBUG if debug else logging.INFO

	logger = logging.getLogger()
	logger.setLevel(level)
	logger.handlers.clear()

	fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")

	fh = logging.FileHandler(log_file)
	fh.setLevel(logging.INFO)
	fh.setFormatter(fmt)

	dh = logging.FileHandler(debug_file)
	dh.setLevel(logging.DEBUG)
	dh.setFormatter(fmt)

	sh = logging.StreamHandler()
	sh.setLevel(level)
	sh.setFormatter(fmt)

	logger.addHandler(fh)
	logger.addHandler(dh)
	logger.addHandler(sh)

	logging.info("Monitor started")
	logging.info(f"Debug mode: {debug}")


def hostname():
	return socket.gethostname()


def send_telegram(bot_token, chat_id, message):
	if not bot_token or not chat_id:
		logging.warning("Telegram BOT_TOKEN or CHAT_ID missing, skip send.")
		return

	url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
	payload = {
		"chat_id": chat_id,
		"text": f"*{hostname()}*\n{message}",
		"parse_mode": "Markdown"
	}
	try:
		requests.post(url, json=payload, timeout=5)
	except Exception as e:
		logging.error(f"Telegram send failed: {e}")


def load_state(state_file):
	if os.path.exists(state_file):
		try:
			with open(state_file, "r") as f:
				return json.load(f)
		except Exception as e:
			logging.error(f"Failed to load state file: {e}")
			return {}
	return {}


def save_state(state_file, state):
	try:
		with open(state_file, "w") as f:
			json.dump(state, f)
	except Exception as e:
		logging.error(f"Failed to save state file: {e}")


def get_display_url(url):
	parsed = urlparse(url)
	return f"{parsed.scheme}://{parsed.netloc}"


# ================= SERVICE CHECK =================

def check_service(service):
	r = subprocess.run(
		["systemctl", "is-active", service],
		stdout=subprocess.PIPE,
		stderr=subprocess.PIPE,
		text=True
	)
	active = r.stdout.strip() == "active"
	logging.debug(f"service={service} active={active} stdout={r.stdout.strip()} stderr={r.stderr.strip()}")
	return active


def confirm_service_down(service, delay_seconds):
	logging.debug(f"service={service} recheck in {delay_seconds}s")
	time.sleep(delay_seconds)
	return not check_service(service)


# ================= DISK / CPU / MEM / IOPS =================

def check_disk(disk_threshold):
	alerts = []
	for p in psutil.disk_partitions(all=False):
		if (
			p.device.startswith("/dev/loop")
			or p.mountpoint.startswith("/snap")
			or "squashfs" in p.fstype
		):
			continue
		try:
			usage = psutil.disk_usage(p.mountpoint)
			logging.debug(f"disk mount={p.mountpoint} usage={usage.percent}%")
			if usage.percent >= disk_threshold:
				alerts.append(f"{p.mountpoint} ({usage.percent}%)")
		except PermissionError:
			continue
		except Exception as e:
			logging.debug(f"disk mount={p.mountpoint} error={e}")
			continue
	return alerts


def check_cpu_load():
	load1, _, _ = os.getloadavg()
	cores = psutil.cpu_count() or 1
	return load1 / cores, load1, cores


def check_memory(ram_threshold, swap_threshold):
	mem = psutil.virtual_memory()
	swap = psutil.swap_memory()
	alert = mem.percent >= ram_threshold or swap.percent >= swap_threshold
	return {
		"ram": mem.percent,
		"swap": swap.percent,
		"alert": alert
	}


def get_iops():
	io1 = psutil.disk_io_counters()
	time.sleep(1)
	io2 = psutil.disk_io_counters()
	return (io2.read_count - io1.read_count) + (io2.write_count - io1.write_count)


# ================= HTTP / WS =================

def check_http(url, check_type="status", timeout=5):
	try:
		r = requests.get(url, timeout=timeout)
		logging.debug(f"http url={url} code={r.status_code}")
		if r.status_code != 200:
			return False

		if check_type == "json":
			try:
				data = r.json()
				logging.debug(f"http json url={url} data={data}")
			except Exception as e:
				logging.debug(f"http json parse failed url={url} err={e}")
				return False
			return data.get("status") == "ok" and data.get("db") == "ok"

		return True
	except Exception as e:
		logging.debug(f"http failed url={url} err={e}")
		return False


def check_websocket(url, timeout=5, insecure_tls=True):
	try:
		sslopt = {"cert_reqs": ssl.CERT_NONE} if insecure_tls else {}
		ws = create_connection(url, timeout=timeout, sslopt=sslopt)
		ws.close()
		return True
	except Exception as e:
		logging.debug(f"ws failed url={url} err={e}")
		return False


# ================= CONFIG PARSING =================

def parse_http_sites_unified(env_value):
	# HTTP_SITES=json|https://x/health,status|https://y
	sites = []
	items = _split_csv(env_value)
	for item in items:
		if "|" not in item:
			sites.append({"url": item, "type": "status"})
			continue
		t, u = item.split("|", 1)
		t = t.strip().lower()
		u = u.strip()
		if t not in ("json", "status"):
			t = "status"
		if u:
			sites.append({"url": u, "type": t})
	return sites


def main():
	_load_env()

	debug = _env_bool("DEBUG", False)
	log_dir = _env("LOG_DIR", "/datastore/bot/logs")
	setup_logging(debug, log_dir)

	bot_token = _env("BOT_TOKEN")
	chat_id = _env("CHAT_ID")

	state_file = _env("STATE_FILE", STATE_FILE_DEFAULT)
	silence_file = _env("SILENCE_FILE", SILENCE_FILE_DEFAULT)

	if os.path.exists(silence_file):
		logging.info("Silence file present, exiting.")
		return

	# thresholds
	disk_threshold = _env_int("DISK_THRESHOLD", 90)
	cpu_load_threshold = _env_float("CPU_LOAD_THRESHOLD", 0.9)
	ram_threshold = _env_int("RAM_THRESHOLD", 80)
	swap_threshold = _env_int("SWAP_THRESHOLD", 20)

	min_iops_baseline = _env_int("MIN_IOPS_BASELINE", 50)
	iops_threshold = _env_float("IOPS_THRESHOLD", 0.9)
	iops_sustain_minutes = _env_int("IOPS_SUSTAIN_MINUTES", 3)

	# service confirmation delay
	recheck_delay = _env_int("RECHECK_DELAY", 5)

	# timeouts
	http_timeout = _env_int("HTTP_TIMEOUT", 5)
	ws_timeout = _env_int("WS_TIMEOUT", 5)
	ws_insecure_tls = _env_bool("WS_INSECURE_TLS", True)

	services = _split_csv(_env("SERVICES", ""))  # required to monitor services
	websockets = _split_csv(_env("WEBSOCKETS", ""))

	# HTTP sites
	http_sites = []
	unified = _env("HTTP_SITES", "")
	if unified:
		http_sites.extend(parse_http_sites_unified(unified))
	else:
		# split lists for backward compatibility
		http_sites.extend([{"url": u, "type": "json"} for u in _split_csv(_env("HTTP_SITES_JSON", ""))])
		http_sites.extend([{"url": u, "type": "status"} for u in _split_csv(_env("HTTP_SITES_STATUS", ""))])

	state = load_state(state_file)
	new_state = {}

	# -------- SERVICES --------
	for svc in services:
		up = check_service(svc)
		key = f"svc_{svc}"

		if not up:
			still_down = confirm_service_down(svc, recheck_delay)
			if still_down and state.get(key, True):
				send_telegram(bot_token, chat_id, f"❌ *Service DOWN*: `{svc}`")
				new_state[key] = False
			else:
				new_state[key] = True
		else:
			if not state.get(key, True):
				send_telegram(bot_token, chat_id, f"✅ *Service UP*: `{svc}`")
			new_state[key] = True

	# -------- HTTP SITES --------
	for site in http_sites:
		url = (site.get("url") or "").strip()
		if not url:
			continue
		check_type = (site.get("type") or "status").strip().lower()
		if check_type not in ("json", "status"):
			check_type = "status"

		display = get_display_url(url)
		key = f"http_{display}_{check_type}"

		http_up = check_http(url, check_type, timeout=http_timeout)
		new_state[key] = http_up

		if state.get(key, True) and not http_up:
			if check_type == "json":
				send_telegram(bot_token, chat_id, f"❌ *Health Check FAILED*: `{display}`")
			else:
				send_telegram(bot_token, chat_id, f"❌ *Site DOWN*: `{display}`")
		elif not state.get(key, True) and http_up:
			send_telegram(bot_token, chat_id, f"✅ *Site UP*: `{display}`")

	# -------- WEBSOCKETS --------
	for ws_url in websockets:
		display = get_display_url(ws_url)
		key = f"ws_{display}"

		ws_up = check_websocket(ws_url, timeout=ws_timeout, insecure_tls=ws_insecure_tls)
		new_state[key] = ws_up

		if state.get(key, True) and not ws_up:
			send_telegram(bot_token, chat_id, f"❌ *WebSocket DOWN*: `{display}`")
		elif not state.get(key, True) and ws_up:
			send_telegram(bot_token, chat_id, f"✅ *WebSocket UP*: `{display}`")

	# -------- DISK --------
	disks = check_disk(disk_threshold)
	disk_alert = bool(disks)
	new_state["disk_alert"] = disk_alert

	if not state.get("disk_alert", False) and disk_alert:
		send_telegram(bot_token, chat_id, "⚠️ *Disk usage critical:*\n" + "\n".join(disks))
	elif state.get("disk_alert", False) and not disk_alert:
		send_telegram(bot_token, chat_id, "✅ *Disk usage normalized*")

	# -------- CPU --------
	cpu_norm, load1, cores = check_cpu_load()
	cpu_alert = cpu_norm >= cpu_load_threshold
	new_state["cpu_alert"] = cpu_alert

	if not state.get("cpu_alert", False) and cpu_alert:
		send_telegram(
			bot_token,
			chat_id,
			f"🔥 *High CPU load*\n"
			f"Load1: `{load1:.2f}`\n"
			f"Cores: `{cores}`\n"
			f"Normalized: `{cpu_norm:.2f}`"
		)
	elif state.get("cpu_alert", False) and not cpu_alert:
		send_telegram(bot_token, chat_id, "✅ *CPU load normalized*")

	# -------- MEMORY --------
	mem = check_memory(ram_threshold, swap_threshold)
	new_state["mem_alert"] = mem["alert"]

	if not state.get("mem_alert", False) and mem["alert"]:
		send_telegram(
			bot_token,
			chat_id,
			f"🚨 *Memory pressure*\n"
			f"RAM: `{mem['ram']}%`\n"
			f"Swap: `{mem['swap']}%`"
		)
	elif state.get("mem_alert", False) and not mem["alert"]:
		send_telegram(bot_token, chat_id, "✅ *Memory usage normalized*")

	# -------- IOPS --------
	iops = get_iops()
	peak = state.get("iops_peak", iops)
	peak = max(peak, iops)

	high_iops = peak >= min_iops_baseline and iops >= peak * iops_threshold
	hits = state.get("iops_hits", 0)
	hits = hits + 1 if high_iops else 0

	new_state["iops_hits"] = hits
	new_state["iops_peak"] = peak

	iops_alert = hits >= iops_sustain_minutes
	new_state["iops_alert"] = iops_alert

	if not state.get("iops_alert", False) and iops_alert:
		send_telegram(bot_token, chat_id, f"🔥 *Sustained high IOPS*: `{iops} ops/sec`")
	elif state.get("iops_alert", False) and not iops_alert:
		send_telegram(bot_token, chat_id, "✅ *IOPS normalized*")

	save_state(state_file, new_state)
	logging.info("Cycle completed")


if __name__ == "__main__":
	main()