#!/usr/bin/env python3

import subprocess
import psutil
import requests
import json
import time
import os
import socket
import ssl
from websocket import create_connection
from urllib.parse import urlparse

# ================= CONFIG =================

BOT_TOKEN = "YOUR_TOKEN"
CHAT_ID = "YOUR_CHAT_ID"

SERVICES = [
	"nginx",
	"php-fpm"
]

# HTTP SITES CONFIG
HTTP_SITES = [
	{
		"url": "https://example.com/health",
		"type": "json"  # json or status
	},
	{
		"url": "https://example2.com",
		"type": "status"
	}
]

# WEBSOCKETS CONFIG
WEBSOCKETS = [
	"wss://ws.example.com"
]

DISK_THRESHOLD = 90
CPU_LOAD_THRESHOLD = 0.9
RAM_THRESHOLD = 80
SWAP_THRESHOLD = 20

MIN_IOPS_BASELINE = 50
IOPS_THRESHOLD = 0.9
IOPS_SUSTAIN_MINUTES = 3

RECHECK_DELAY = 5  # seconds for service confirmation

STATE_FILE = "/var/tmp/monitor_state.json"
SILENCE_FILE = "/etc/monitor.silence"

# =========================================

def hostname():
	return socket.gethostname()

def send_telegram(message):
	url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
	payload = {
		"chat_id": CHAT_ID,
		"text": f"*{hostname()}*\n{message}",
		"parse_mode": "Markdown"
	}
	try:
		requests.post(url, json=payload, timeout=5)
	except:
		pass

def load_state():
	if os.path.exists(STATE_FILE):
		with open(STATE_FILE, "r") as f:
			return json.load(f)
	return {}

def save_state(state):
	with open(STATE_FILE, "w") as f:
		json.dump(state, f)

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
	return r.stdout.strip() == "active"

def confirm_service_down(service):
	time.sleep(RECHECK_DELAY)
	return not check_service(service)

# ================= HTTP CHECK =================

def check_http(url, check_type="status", timeout=5):
	try:
		r = requests.get(url, timeout=timeout)

		if r.status_code != 200:
			return False

		if check_type == "json":
			try:
				data = r.json()
				return data.get("status") == "ok" and data.get("db") == "ok"
			except:
				return False

		return True

	except:
		return False

# ================= WEBSOCKET CHECK =================

def check_websocket(url, timeout=5):
	try:
		ws = create_connection(
			url,
			timeout=timeout,
			sslopt={"cert_reqs": ssl.CERT_NONE}
		)
		ws.close()
		return True
	except:
		return False

# ================= SYSTEM CHECKS =================

def check_disk():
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
			if usage.percent >= DISK_THRESHOLD:
				alerts.append(f"{p.mountpoint} ({usage.percent}%)")
		except PermissionError:
			continue
	return alerts

def check_cpu_load():
	load1, _, _ = os.getloadavg()
	cores = psutil.cpu_count()
	return load1 / cores, load1, cores

def check_memory():
	mem = psutil.virtual_memory()
	swap = psutil.swap_memory()
	return {
		"ram": mem.percent,
		"swap": swap.percent,
		"alert": mem.percent >= RAM_THRESHOLD or swap.percent >= SWAP_THRESHOLD
	}

def get_iops():
	io1 = psutil.disk_io_counters()
	time.sleep(1)
	io2 = psutil.disk_io_counters()
	return (io2.read_count - io1.read_count) + (io2.write_count - io1.write_count)

# ================= MAIN =================

def main():

	if os.path.exists(SILENCE_FILE):
		return

	state = load_state()
	new_state = {}

	# -------- SERVICES --------
	for svc in SERVICES:
		up = check_service(svc)
		key = f"svc_{svc}"

		if not up:
			still_down = confirm_service_down(svc)
			if still_down and state.get(key, True):
				send_telegram(f"❌ *Service DOWN*: `{svc}`")
				new_state[key] = False
			else:
				new_state[key] = True
		else:
			if not state.get(key, True):
				send_telegram(f"✅ *Service UP*: `{svc}`")
			new_state[key] = True

	# -------- HTTP SITES --------
	for site in HTTP_SITES:
		url = site["url"]
		check_type = site.get("type", "status")
		display = get_display_url(url)
		key = f"http_{display}"

		http_up = check_http(url, check_type)
		new_state[key] = http_up

		if state.get(key, True) and not http_up:
			if check_type == "json":
				send_telegram(f"❌ *Health Check FAILED*: `{display}`")
			else:
				send_telegram(f"❌ *Site DOWN*: `{display}`")
		elif not state.get(key, True) and http_up:
			send_telegram(f"✅ *Site UP*: `{display}`")

	# -------- WEBSOCKETS --------
	for ws_url in WEBSOCKETS:
		display = get_display_url(ws_url)
		key = f"ws_{display}"

		ws_up = check_websocket(ws_url)
		new_state[key] = ws_up

		if state.get(key, True) and not ws_up:
			send_telegram(f"❌ *WebSocket DOWN*: `{display}`")
		elif not state.get(key, True) and ws_up:
			send_telegram(f"✅ *WebSocket UP*: `{display}`")

	# -------- DISK --------
	disks = check_disk()
	disk_alert = bool(disks)
	new_state["disk_alert"] = disk_alert

	if not state.get("disk_alert", False) and disk_alert:
		send_telegram("⚠️ *Disk usage critical:*\n" + "\n".join(disks))
	elif state.get("disk_alert", False) and not disk_alert:
		send_telegram("✅ *Disk usage normalized*")

	# -------- CPU --------
	cpu_norm, load1, cores = check_cpu_load()
	cpu_alert = cpu_norm >= CPU_LOAD_THRESHOLD
	new_state["cpu_alert"] = cpu_alert

	if not state.get("cpu_alert", False) and cpu_alert:
		send_telegram(
			f"🔥 *High CPU load*\n"
			f"Load1: `{load1:.2f}`\n"
			f"Cores: `{cores}`\n"
			f"Normalized: `{cpu_norm:.2f}`"
		)
	elif state.get("cpu_alert", False) and not cpu_alert:
		send_telegram("✅ *CPU load normalized*")

	# -------- MEMORY --------
	mem = check_memory()
	new_state["mem_alert"] = mem["alert"]

	if not state.get("mem_alert", False) and mem["alert"]:
		send_telegram(
			f"🚨 *Memory pressure*\n"
			f"RAM: `{mem['ram']}%`\n"
			f"Swap: `{mem['swap']}%`"
		)
	elif state.get("mem_alert", False) and not mem["alert"]:
		send_telegram("✅ *Memory usage normalized*")

	# -------- IOPS --------
	iops = get_iops()
	peak = state.get("iops_peak", iops)
	peak = max(peak, iops)

	high_iops = peak >= MIN_IOPS_BASELINE and iops >= peak * IOPS_THRESHOLD
	hits = state.get("iops_hits", 0)
	hits = hits + 1 if high_iops else 0

	new_state["iops_hits"] = hits
	new_state["iops_peak"] = peak

	iops_alert = hits >= IOPS_SUSTAIN_MINUTES
	new_state["iops_alert"] = iops_alert

	if not state.get("iops_alert", False) and iops_alert:
		send_telegram(f"🔥 *Sustained high IOPS*: `{iops} ops/sec`")
	elif state.get("iops_alert", False) and not iops_alert:
		send_telegram("✅ *IOPS normalized*")

	save_state(new_state)

if __name__ == "__main__":
	main()
