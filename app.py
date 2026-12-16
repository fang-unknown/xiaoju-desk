#!/usr/bin/env python3
"""
XiaoJu Desk — Turn an idle OLED smartphone into a pure-black desktop companion terminal.
Zero third-party Python dependencies required. Python 3.9+ standard library only.
"""
import hashlib
import json
import os
import platform
import re
import shutil
import socket
import ssl
import struct
import subprocess
import threading
import time
import urllib.error
import urllib.request
import uuid
import zlib
from collections import deque
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = Path(os.getenv("XIAOJU_CONFIG", str(BASE_DIR / "config.json")))

DEFAULT_CONFIG = {
    "port": 8088,
    "title": "XIAOJU DESK",
    "weather_city": "",
    "pve": {"host": "", "port": 8006, "token": ""},
    "net_targets": [
        {"name": "DNS-CN", "host": "223.5.5.5", "port": 53},
        {"name": "DNS-Global", "host": "1.1.1.1", "port": 443},
    ],
    "services": [
        {"name": "XiaoJu UI", "host": "127.0.0.1", "port": 8088, "path": "/api/presence", "kind": "http"},
    ],
    "extra_hosts": [],
}


def load_config():
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    if CONFIG_PATH.exists():
        try:
            user_cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(user_cfg, dict):
                cfg.update(user_cfg)
        except Exception as e:
            print(f"[warn] Failed to parse {CONFIG_PATH}: {e}", flush=True)
    if os.getenv("PORT"):
        cfg["port"] = int(os.getenv("PORT"))
    if os.getenv("WEATHER_CITY"):
        cfg["weather_city"] = os.getenv("WEATHER_CITY")
    if os.getenv("PVE_HOST"):
        cfg.setdefault("pve", {})["host"] = os.getenv("PVE_HOST")
    if os.getenv("PVE_TOKEN"):
        cfg.setdefault("pve", {})["token"] = os.getenv("PVE_TOKEN")
    return cfg


CFG = load_config()
PORT = int(CFG.get("port", 8088))
WEATHER_CITY = str(CFG.get("weather_city", "")).strip()
_PVE_CFG = CFG.get("pve") or {}
PVE_HOST = str(_PVE_CFG.get("host", "")).strip()
PVE_PORT = int(_PVE_CFG.get("port", 8006))
PVE_TOKEN = str(_PVE_CFG.get("token", "")).strip()
CTX = ssl._create_unverified_context()

lock = threading.Lock()
state = {
    "title": CFG.get("title", "XIAOJU DESK"),
    "updated_at": "--",
    "local": {},
    "pve": {"configured": False},
    "hosts": [],
    "net": [],
    "services": [],
    "hw_primary": {},
    "weather": {"kind": "clear", "label": "晴", "temp_c": "--"},
    "presence": {"idle_sec": 0, "sound_db": -65.0, "talking": False, "present": True, "deep_sleep": False, "seated_min": 0, "hydrate_ts": 0, "return_ts": 0},
}


def get_lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"
    finally:
        s.close()


def fmt_uptime(sec):
    if not sec or sec < 0:
        return "--", 0
    d, rem = divmod(int(sec), 86400)
    h, rem = divmod(rem, 3600)
    m = rem // 60
    return (f"{d}天{h}小时" if d else f"{h}小时{m}分"), d


def tcp_probe(host, port, timeout=1.2):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(timeout)
    t0 = time.monotonic()
    try:
        ok = s.connect_ex((host, int(port))) == 0
        ms = round((time.monotonic() - t0) * 1000, 1) if ok else None
    except Exception:
        ok, ms = False, None
    finally:
        s.close()
    return ok, ms


def fetch_json(url, timeout=2.5):
    if not url:
        return {}
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", errors="ignore"))
    except Exception:
        return {}


_prev_linux_cpu = None


def collect_local_metrics():
    """Zero-dependency cross-platform local host metrics (macOS / Linux / Windows)."""
    global _prev_linux_cpu
    sysname = platform.system()
    hostname = socket.gethostname().split(".")[0]
    cpu_pct = 0.0
    mem_pct = 0.0
    mem_used = 0.0
    mem_tot = 0.0
    load1 = 0.0
    up_sec = 0

    try:
        load1 = round(os.getloadavg()[0], 2)
    except Exception:
        load1 = 0.0

    try:
        du = shutil.disk_usage(str(BASE_DIR))
        disk_pct = round((du.used / du.total) * 100, 1) if du.total else 0.0
        free_gb = round(du.free / (1024 ** 3), 1)
    except Exception:
        disk_pct, free_gb = 0.0, 0.0

    if sysname == "Darwin":
        try:
            mem_bytes = int(subprocess.check_output(["sysctl", "-n", "hw.memsize"], text=True).strip())
            mem_tot = round(mem_bytes / (1024 ** 3), 1)
            vm = subprocess.check_output(["vm_stat"], text=True)
            ps_m = re.search(r"page size of (\d+) bytes", vm)
            page_sz = int(ps_m.group(1)) if ps_m else 16384
            pages = {}
            for line in vm.splitlines():
                m = re.match(r"^([^:]+):\s+(\d+)\.", line)
                if m:
                    pages[m.group(1).strip()] = int(m.group(2))
            used_pages = (
                pages.get("Pages active", 0)
                + pages.get("Pages wired down", 0)
                + pages.get("Pages occupied by compressor", 0)
            )
            mem_used = round((used_pages * page_sz) / (1024 ** 3), 1)
            mem_pct = round(min(100.0, (mem_used / mem_tot) * 100), 1) if mem_tot else 0.0
        except Exception:
            pass
        try:
            top_out = subprocess.check_output(["top", "-l", "1", "-n", "0"], text=True, timeout=3)
            m = re.search(r"CPU usage:\s+([\d.]+)% user,\s+([\d.]+)% sys", top_out)
            if m:
                cpu_pct = round(float(m.group(1)) + float(m.group(2)), 1)
        except Exception:
            cpu_pct = round(min(100.0, load1 * 15), 1)
        try:
            bt = subprocess.check_output(["sysctl", "-n", "kern.boottime"], text=True)
            m = re.search(r"sec = (\d+)", bt)
            if m:
                up_sec = max(0, int(time.time()) - int(m.group(1)))
        except Exception:
            pass

    elif sysname == "Linux":
        try:
            parts = Path("/proc/stat").read_text().splitlines()[0].split()[1:]
            vals = [int(x) for x in parts[:8]]
            idle = vals[3] + vals[4]
            total = sum(vals)
            if _prev_linux_cpu is not None:
                d_tot = total - _prev_linux_cpu[0]
                d_idle = idle - _prev_linux_cpu[1]
                if d_tot > 0:
                    cpu_pct = round((1.0 - d_idle / d_tot) * 100, 1)
            _prev_linux_cpu = (total, idle)
        except Exception:
            pass
        try:
            mi = {}
            for line in Path("/proc/meminfo").read_text().splitlines():
                k, v = line.split(":", 1)
                mi[k] = int(v.strip().split()[0])
            tot_kb = mi.get("MemTotal", 0)
            avail_kb = mi.get("MemAvailable", mi.get("MemFree", 0))
            if tot_kb:
                mem_tot = round(tot_kb / (1024 ** 2), 1)
                mem_used = round((tot_kb - avail_kb) / (1024 ** 2), 1)
                mem_pct = round(((tot_kb - avail_kb) / tot_kb) * 100, 1)
        except Exception:
            pass
        try:
            up_sec = int(float(Path("/proc/uptime").read_text().split()[0]))
        except Exception:
            pass

    else:
        up_sec = int(time.monotonic())

    up_str, up_days = fmt_uptime(up_sec)
    return {
        "ok": True,
        "hostname": hostname,
        "cpu": cpu_pct,
        "mem_pct": mem_pct,
        "mem_used": mem_used,
        "mem_tot": mem_tot,
        "disk_pct": disk_pct,
        "free_gb": free_gb,
        "load1": load1,
        "uptime": up_str,
        "uptime_days": up_days,
    }


def fetch_pve():
    if not (PVE_HOST and PVE_TOKEN):
        return {"configured": False}
    scheme = "https"
    endpoint = f"{scheme}://{PVE_HOST}:{PVE_PORT}/api2/json/cluster/resources"
    req = urllib.request.Request(endpoint, headers={"Authorization": f"PVEAPIToken={PVE_TOKEN}"})
    out = {"configured": True, "ok": True, "nodes": [], "vms": [], "storages": []}
    try:
        with urllib.request.urlopen(req, timeout=4.0, context=CTX) as r:
            data = json.loads(r.read().decode("utf-8", errors="ignore")).get("data") or []
        for item in data:
            t = item.get("type")
            if t == "node":
                maxmem = item.get("maxmem") or 1
                up_str, up_days = fmt_uptime(item.get("uptime", 0))
                out["nodes"].append({
                    "name": item.get("node"),
                    "status": item.get("status"),
                    "cpu": round((item.get("cpu") or 0) * 100, 1),
                    "mem_pct": round((item.get("mem") or 0) / maxmem * 100, 1),
                    "mem_used": round((item.get("mem") or 0) / 1024**3, 1),
                    "mem_tot": round(maxmem / 1024**3, 1),
                    "uptime": up_str,
                    "uptime_days": up_days,
                })
            elif t in ("qemu", "lxc"):
                out["vms"].append({
                    "id": item.get("vmid"),
                    "name": item.get("name") or f"VM-{item.get('vmid')}",
                    "status": item.get("status"),
                    "cpu": round((item.get("cpu") or 0) * 100, 1),
                    "mem_gb": round((item.get("mem") or 0) / 1024**3, 1),
                })
            elif t == "storage" and item.get("maxdisk"):
                maxd = item["maxdisk"]
                used = item.get("disk") or 0
                out["storages"].append({
                    "name": item.get("storage"),
                    "pct": round(used / maxd * 100, 1),
                    "free_gb": round((maxd - used) / 1024**3, 1),
                })
        out["vms"].sort(key=lambda x: (0 if x["status"] == "running" else 1, x["id"]))
        out["storages"].sort(key=lambda x: -x["pct"])
    except Exception as e:
        out["ok"], out["error"] = False, str(e)
    return out


def fetch_net():
    res = []
    for item in CFG.get("net_targets") or []:
        ok, ms = tcp_probe(item["host"], item["port"], 1.2)
        res.append({"name": item["name"], "ok": ok, "ms": ms})
    return res


def probe_service(item):
    name = item.get("name", "Service")
    kind = item.get("kind", "http")
    host = item.get("host", "127.0.0.1")
    port = int(item.get("port", 80))
    path = item.get("path", "/")
    if kind == "tcp":
        ok, ms = tcp_probe(host, port, 1.2)
        return {"name": name, "ok": ok, "ms": ms, "detail": f"{ms}ms" if ok else "DOWN"}
    scheme = "https" if kind == "https" else "http"
    url = item.get("url") or f"{scheme}://{host}:{port}{path}"
    t0 = time.monotonic()
    req = urllib.request.Request(url, headers={"User-Agent": "XiaoJuDesk/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=2.2, context=CTX) as r:
            code = r.getcode()
            ms = round((time.monotonic() - t0) * 1000, 1)
            detail = "200 OK" if code == 200 else f"HTTP {code}"
            return {"name": name, "ok": True, "ms": ms, "detail": detail}
    except urllib.error.HTTPError as e:
        ms = round((time.monotonic() - t0) * 1000, 1)
        ok = e.code in (401, 403, 405, 301, 302)
        return {"name": name, "ok": ok, "ms": ms, "detail": f"AUTH {e.code}" if ok else f"ERR {e.code}"}
    except Exception:
        return {"name": name, "ok": False, "ms": None, "detail": "DOWN"}


def fetch_services():
    return [probe_service(item) for item in (CFG.get("services") or [])]


def classify_weather(code_str, desc):
    c = int(code_str) if str(code_str).isdigit() else 113
    dl = (desc or "").lower()
    if any(k in dl for k in ("snow", "sleet", "blizzard", "ice")) or c in (179, 182, 185, 227, 230, 323, 326, 329, 332, 335, 338, 350, 368, 371, 374, 377, 392, 395):
        return "snow", "雪"
    if any(k in dl for k in ("rain", "drizzle", "shower", "thunder", "storm")) or c in (176, 200, 263, 266, 281, 284, 293, 296, 299, 302, 305, 308, 311, 314, 353, 356, 359, 362, 365, 386, 389):
        return "rain", "雨"
    if any(k in dl for k in ("cloud", "overcast", "mist", "fog", "haze")) or c in (116, 119, 122, 143, 248, 260):
        return "cloudy", ("阴" if "overcast" in dl or c == 122 else "多云")
    return "clear", "晴"


def fetch_weather():
    url = f"https://wttr.in/{WEATHER_CITY}?format=j1" if WEATHER_CITY else "https://wttr.in/?format=j1"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "curl/8.0"})
        with urllib.request.urlopen(req, timeout=6.0) as r:
            j = json.loads(r.read().decode("utf-8", errors="ignore"))
        cc = (j.get("current_condition") or [{}])[0]
        code = cc.get("weatherCode", "113")
        desc = ((cc.get("weatherDesc") or [{}])[0]).get("value", "")
        kind, label = classify_weather(code, desc)
        return {"kind": kind, "label": label, "temp_c": cc.get("temp_C", "--")}
    except Exception:
        return None

def build_hosts_list(local_m, pve_m):
    hosts = []
    if pve_m.get("configured") and pve_m.get("ok") and pve_m.get("nodes"):
        n = pve_m["nodes"][0]
        free_gb = pve_m["storages"][0]["free_gb"] if pve_m.get("storages") else "--"
        hosts.append({
            "name": f"PVE · {n.get('name', 'node')}",
            "badge": f"VM {sum(1 for v in pve_m.get('vms', []) if v['status']=='running')}/{len(pve_m.get('vms', []))}",
            "ok": True,
            "cpu": n.get("cpu", 0),
            "mem_pct": n.get("mem_pct", 0),
            "mem_txt": f"{n.get('mem_used', 0)}/{n.get('mem_tot', 0)}G",
            "detail": f"运行 {n.get('uptime', '--')} · 存储剩余 {free_gb}G",
            "warn": False,
        })
    hosts.append({
        "name": f"HOST · {local_m.get('hostname', 'local')}",
        "badge": f"UP {local_m.get('uptime', '--')}",
        "ok": True,
        "cpu": local_m.get("cpu", 0),
        "mem_pct": local_m.get("mem_pct", 0),
        "mem_txt": f"{local_m.get('mem_used', 0)}/{local_m.get('mem_tot', 0)}G",
        "detail": f"磁盘 {local_m.get('disk_pct', 0)}% (剩 {local_m.get('free_gb', 0)}G) · 负载 {local_m.get('load1', 0)}",
        "warn": (local_m.get("disk_pct", 0) >= 92),
    })
    for eh in (CFG.get("extra_hosts") or [])[:2]:
        m = fetch_json(eh.get("metrics_url", ""))
        hosts.append({
            "name": eh.get("name", "NODE"),
            "badge": "ONLINE" if m else "OFFLINE",
            "ok": bool(m),
            "cpu": m.get("cpu", 0),
            "mem_pct": m.get("mem_pct", 0),
            "mem_txt": f"{m.get('mem_used', '--')}/{m.get('mem_tot', '--')}G",
            "detail": f"磁盘 {m.get('disk_pct', '--')}% (剩 {m.get('free_gb', '--')}G)",
            "warn": (m.get("disk_pct", 0) >= 90),
        })
    return hosts


def poll_loop():
    last_w = 0
    while True:
        loc = collect_local_metrics()
        pve = fetch_pve()
        net = fetch_net()
        services = fetch_services()
        hosts = build_hosts_list(loc, pve)
        now = time.monotonic()
        w = None
        if now - last_w > 900 or state["weather"].get("temp_c") == "--":
            w = fetch_weather()
            if w:
                last_w = now
        with lock:
            state["updated_at"] = datetime.now().strftime("%H:%M:%S")
            state["local"] = loc
            state["pve"] = pve
            state["hosts"] = hosts
            state["net"] = net
            state["services"] = services
            state["hw_primary"] = loc
            if w:
                state["weather"] = w
        time.sleep(5)


HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no" />
<meta name="color-scheme" content="dark" />
<meta name="theme-color" content="#000000" />
<meta name="mobile-web-app-capable" content="yes" />
<meta name="apple-mobile-web-app-capable" content="yes" />
<link rel="manifest" href="/manifest.json" />
<link rel="icon" type="image/png" href="/icon-192.png" />
<title>XiaoJu Desk · OLED StandBy</title>
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; -webkit-tap-highlight-color: transparent; }
  html, body {
    background: #000000 !important;
    width: 100%;
    height: 100%;
    overflow: hidden;
    user-select: none;
    touch-action: none;
    font-family: -apple-system, BlinkMacSystemFont, "SF Pro Display", "PingFang SC", monospace;
  }
  canvas#stage {
    position: fixed;
    top: 0; left: 0;
    width: 100%;
    height: 100%;
    display: block;
    background: #000000;
  }
  .fs-btn {
    position: fixed;
    top: 10px;
    right: 14px;
    z-index: 30;
    background: #000;
    color: rgba(255,255,255,0.32);
    border: 1px solid rgba(255,255,255,0.12);
    border-radius: 999px;
    padding: 4px 10px;
    font-size: 10px;
    cursor: pointer;
  }
  :fullscreen .fs-btn, :-webkit-full-screen .fs-btn { opacity: 0; pointer-events: none; }
  @media (display-mode: fullscreen), (display-mode: standalone) { .fs-btn { opacity: 0; pointer-events: none; } }
</style>
</head>
<body>
<canvas id="stage"></canvas>
<button class="fs-btn" onclick="toggleFS()">FULLSCREEN</button>

<script>
const canvas = document.getElementById('stage');
const ctx = canvas.getContext('2d');
let W = 0, H = 0, DPR = 1, PORTRAIT_ROT = false, PHYS_W = 0, PHYS_H = 0;

function applyCanvasTransform() {
  ctx.setTransform(DPR, 0, 0, DPR, 0, 0);
  if (PORTRAIT_ROT) {
    ctx.translate(0, PHYS_H);
    ctx.rotate(-Math.PI / 2);
  }
}

function resize() {
  DPR = Math.min(window.devicePixelRatio || 1, 2);
  PHYS_W = window.innerWidth;
  PHYS_H = window.innerHeight;
  PORTRAIT_ROT = (PHYS_H > PHYS_W);
  W = PORTRAIT_ROT ? PHYS_H : PHYS_W;
  H = PORTRAIT_ROT ? PHYS_W : PHYS_H;
  canvas.width = Math.floor(PHYS_W * DPR);
  canvas.height = Math.floor(PHYS_H * DPR);
  applyCanvasTransform();
}
window.addEventListener('resize', resize);
resize();

function toggleFS() {
  const el = document.documentElement;
  if (document.fullscreenElement || document.webkitFullscreenElement) {
    (document.exitFullscreen || document.webkitExitFullscreen)?.call(document);
  } else {
    (el.requestFullscreen || el.webkitRequestFullscreen)?.call(el);
  }
}

// PWA Service Worker + 任意轻点自动兜底恢复全屏
if ('serviceWorker' in navigator) {
  navigator.serviceWorker.register('/sw.js').catch(() => {});
}
function ensureFS() {
  const isPwaFS = window.matchMedia && (window.matchMedia('(display-mode: fullscreen)').matches || window.matchMedia('(display-mode: standalone)').matches);
  if (!isPwaFS && !document.fullscreenElement && !document.webkitFullscreenElement) {
    const el = document.documentElement;
    (el.requestFullscreen || el.webkitRequestFullscreen)?.call(el)?.catch?.(() => {});
  }
}
window.addEventListener('touchstart', ensureFS, { passive: true });
window.addEventListener('mousedown', ensureFS, { passive: true });

// ===== 实时遥测数据 =====
let D = {
  mode: 'local',
  hostTitle: 'XIAOJU DESK',
  pve: { cpu: 8, mem: 42, memUsed: 6.8, memTot: 16.0, freeGb: 128.0, stPct: 48, uptime: '1天2小时', upDays: 1, ok: true },
  hwPve: { cpu_temp: null, nvme_temp: null, board_temp: null, cpu_ghz: null, load1: 0.4, disk_pct: 48, free_gb: 128 },
  hosts: [],
  nets: [], services: [], vms: [], runVms: 0,
  netOk: true, svcOk: true,
  weather: { kind: 'clear', label: '晴', temp_c: '22' },
  alerts: []
};

function fmtSpd(bps) {
  if (!bps || bps < 1024) return '0K';
  if (bps >= 1048576) return (bps / 1048576).toFixed(1) + 'M';
  return Math.round(bps / 1024) + 'K';
}

let localAppVer = null;
async function fetchStatus() {
  try {
    const j = await (await fetch('/api/status', { cache: 'no-store' })).json();
    if (j.app_ver) {
      if (!localAppVer) localAppVer = j.app_ver;
      else if (localAppVer !== j.app_ver) { location.reload(); return; }
    }
    const p = j.pve || {}, loc = j.local || {}, nets = j.net || [], svcs = j.services || [];
    const usePve = !!(p.configured && p.ok && p.nodes && p.nodes[0]);
    D.mode = usePve ? 'pve' : 'local';
    D.hostTitle = j.title || (usePve ? 'HOMELAB STATUS' : 'XIAOJU DESK');
    D.pve.ok = usePve ? true : (loc.ok !== false);
    D.netOk = nets.length === 0 || nets.every(x => x.ok);
    D.svcOk = svcs.length === 0 || svcs.every(x => x.ok);
    D.nets = nets;
    D.services = svcs;
    D.vms = p.vms || [];
    D.runVms = D.vms.filter(v => v.status === 'running').length;
    D.hosts = j.hosts || [];

    if (usePve) {
      const n = p.nodes[0];
      D.pve.cpu = n.cpu || 0; D.pve.mem = n.mem_pct || 0;
      D.pve.memUsed = n.mem_used || 0; D.pve.memTot = n.mem_tot || 16;
      D.pve.uptime = n.uptime || '--'; D.pve.upDays = n.uptime_days || 0;
      if (p.storages && p.storages[0]) {
        D.pve.freeGb = p.storages[0].free_gb || 0; D.pve.stPct = p.storages[0].pct || 0;
      }
    } else if (loc && typeof loc.cpu === 'number') {
      D.pve.cpu = loc.cpu || 0; D.pve.mem = loc.mem_pct || 0;
      D.pve.memUsed = loc.mem_used || 0; D.pve.memTot = loc.mem_tot || 16;
      D.pve.uptime = loc.uptime || '--'; D.pve.upDays = loc.uptime_days || 0;
      D.pve.freeGb = loc.free_gb || 0; D.pve.stPct = loc.disk_pct || 0;
    }
    if (j.hw_primary && Object.keys(j.hw_primary).length) D.hwPve = j.hw_primary;
    else if (loc) D.hwPve = loc;
    if (j.weather && j.weather.kind) D.weather = j.weather;

    const al = [];
    if (p.configured && !p.ok) al.push('PVE离线');
    if (!D.netOk) al.push('网络波动');
    if (!D.svcOk) al.push('服务异常');
    if ((D.pve.stPct || 0) >= 92) al.push(`磁盘${D.pve.stPct}%(剩${D.pve.freeGb}G)`);
    if ((D.hwPve.cpu_temp || 0) >= 80) al.push(`高温${D.hwPve.cpu_temp}°C`);
    D.alerts = al;
  } catch (e) {}
}
fetchStatus();
setInterval(fetchStatus, 5000);

// ===== 实时存在感（Mac 键鼠 + 麦克风声音 + 按需25秒前置摄像头追脸 + 久坐喝水提醒 + 10分钟全黑休息）=====
let P = { idle_sec: 0, sound_db: -65, talking: false, present: true, deep_sleep: false, seated_min: 0, hydrate_ts: 0, return_ts: 0 };
let seenReturnTs = 0;
let seenHydrateTs = 0;
let hydrateActive = false;
let eyeWelcomeUntil = 0;
let lastNoteAt = 0;
const zzzList = [];
const noteList = [];

// 按需前置摄像头（平时彻底关闭，仅触发时开 12 秒后自动 stop 降温）
let camActiveUntil = 0, camStream = null, camVideo = null, camPrev = null;
let camTrackX = 0, camTrackY = 0, camHasTarget = false, lastCamAutoAt = 0;
const camCvs = document.createElement('canvas');
camCvs.width = 64; camCvs.height = 48;
const camCtx = camCvs.getContext('2d', { willReadFrequently: true });

async function wakeFrontCamera(durationMs = 12000) {
  const now = performance.now();
  camActiveUntil = Math.max(camActiveUntil, now + durationMs);
  if (camStream) return;
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) return;
  try {
    camStream = await navigator.mediaDevices.getUserMedia({
      video: { facingMode: 'user', width: 160, height: 120 }, audio: false
    });
    camVideo = document.createElement('video');
    camVideo.srcObject = camStream;
    camVideo.muted = true;
    camVideo.playsInline = true;
    await camVideo.play();
    camPrev = null;
  } catch (e) {
    camStream = null;
  }
}

function stopFrontCamera() {
  if (camStream) {
    camStream.getTracks().forEach(tr => tr.stop());
    if (camVideo) {
      try { camVideo.pause(); camVideo.srcObject = null; } catch (e) {}
    }
    camStream = null;
    camVideo = null;
    camPrev = null;
    camHasTarget = false;
  }
}

setInterval(() => {
  const now = performance.now();
  if (camStream && now > camActiveUntil) {
    stopFrontCamera();
    return;
  }
  if (!camVideo || camVideo.readyState < 2) return;
  try {
    camCtx.drawImage(camVideo, 0, 0, 64, 48);
    const cur = camCtx.getImageData(0, 0, 64, 48).data;
    let mx = 0, my = 0, mCnt = 0; // 运动重心
    let sx = 0, sy = 0, sCnt = 0; // 肤色人脸重心（YCbCr 模型）
    for (let y = 2; y < 46; y += 2) {
      for (let x = 2; x < 62; x += 2) {
        const i = (y * 64 + x) * 4;
        const r = cur[i], g = cur[i+1], b = cur[i+2];
        // YCbCr 肤色区间（兼容室内暖/冷光）
        const cb = 128 - 0.168736 * r - 0.331264 * g + 0.5 * b;
        const cr = 128 + 0.5 * r - 0.418688 * g - 0.081312 * b;
        if (r > 60 && r > g && r > b && cb >= 77 && cb <= 127 && cr >= 133 && cr <= 175) {
          sx += x; sy += y; sCnt++;
        }
        if (camPrev) {
          const diff = Math.abs(r - camPrev[i]) + Math.abs(g - camPrev[i+1]) + Math.abs(b - camPrev[i+2]);
          if (diff > 42) { mx += x; my += y; mCnt++; }
        }
      }
    }
    let tx = null, ty = null;
    if (mCnt > 10 && sCnt > 12) {
      tx = ((mx / mCnt) * 0.55 + (sx / sCnt) * 0.45) / 64;
      ty = ((my / mCnt) * 0.55 + (sy / sCnt) * 0.45) / 48;
    } else if (mCnt > 10) {
      tx = (mx / mCnt) / 64; ty = (my / mCnt) / 48;
    } else if (sCnt > 16) {
      tx = (sx / sCnt) / 64; ty = (sy / sCnt) / 48;
    }
    if (tx !== null) {
      // 如果横屏下摄像头返回的是竖屏帧 (videoHeight > videoWidth)，自动矫正坐标系
      let hx = tx, hy = ty;
      if (camVideo.videoHeight > camVideo.videoWidth) {
        hx = ty;
        hy = 1 - tx;
      }
      // 镜像水平方向，大幅放大转向灵敏度
      const nx = 1 - hx;
      camTrackX = Math.max(-160, Math.min(160, (nx - 0.5) * 420));
      camTrackY = Math.max(-65, Math.min(65, (hy - 0.5) * 200));
      camHasTarget = true;
    }
    camPrev = new Uint8ClampedArray(cur);
  } catch (e) {}
}, 100);

async function fetchPresence() {
  try {
    const j = await (await fetch('/api/presence', { cache: 'no-store' })).json();
    if (!j || typeof j.idle_sec !== 'number') return;
    P = j;
    const now = performance.now();
    // 1. 刚回到桌前：开心迎接 + 按需开启 25 秒前置摄像头追脸
    if (j.return_ts && j.return_ts !== seenReturnTs) {
      if (seenReturnTs !== 0) {
        eyeWelcomeUntil = now + 3600;
        wakeFrontCamera(25000);
      }
      seenReturnTs = j.return_ts;
    }
    // 1.5 连续久坐满 1 小时：像素小猫端水杯出来提醒喝水休息！
    if (j.hydrate_ts && j.hydrate_ts !== seenHydrateTs) {
      if (seenHydrateTs !== 0 || j.seated_min >= 60) {
        hydrateActive = true;
      }
      seenHydrateTs = j.hydrate_ts;
    }
    if (j.deep_sleep) {
      hydrateActive = false;
      stopFrontCamera();
    }
    // 2. 正在说话/拍手：顺延互动时间，如果在猫眼态且距上次开摄像头 > 35s，按需开 25 秒看你说话
    if (j.talking) {
      if (scene === 'camp') {
        lastInteract = now;
        if (now - lastNoteAt > 900) {
          lastNoteAt = now;
          noteList.push({ x: W * 0.31 + (Math.random() - 0.5) * 30, y: H * 0.48, vy: -0.75, life: 1 });
        }
      } else if (scene === 'eyes' && now - lastCamAutoAt > 35000) {
        lastCamAutoAt = now;
        wakeFrontCamera(25000);
      }
    }
  } catch (e) {}
}
fetchPresence();
setInterval(fetchPresence, 800);

// ===== 小橘子语音助手状态轮询（字幕同步，Mac mini 扬声器实时发声） =====
let V = { phase: 'idle', text: '', utterance_id: 0, ts: 0 };
let seenUtteranceId = 0;
let voiceSubHideAt = 0;

async function fetchVoiceState() {
  try {
    const j = await (await fetch('/api/voice_state', { cache: 'no-store' })).json();
    if (!j || !j.phase) return;
    V = j;
    if (j.phase === 'speaking' && j.utterance_id && j.utterance_id !== seenUtteranceId) {
      seenUtteranceId = j.utterance_id;
      voiceSubHideAt = performance.now() + Math.max(5500, (j.text || '').length * 240 + 2500);
    }
  } catch (e) {}
}
setInterval(fetchVoiceState, 350);

function isVoiceStageActive(t) {
  return V.phase === 'listening' || V.phase === 'thinking' || V.phase === 'speaking' || (t < voiceSubHideAt && !!V.text);
}

function wrapVoiceLines(text, maxW, maxLines) {
  const lines = [];
  let cur = '';
  for (const ch of String(text || '')) {
    const nxt = cur + ch;
    if (ctx.measureText(nxt).width > maxW && cur) {
      lines.push(cur);
      cur = ch;
      if (lines.length >= maxLines) break;
    } else {
      cur = nxt;
    }
  }
  if (cur && lines.length < maxLines) lines.push(cur);
  else if (cur && lines.length === maxLines) lines[maxLines - 1] = lines[maxLines - 1].slice(0, -1) + '…';
  return lines;
}

function drawVoiceStage(t) {
  const phase = V.phase === 'listening' ? 'listening' : (V.phase === 'thinking' ? 'thinking' : 'speaking');
  const cx = W * 0.5;
  const cy = H * 0.37;
  const u = Math.max(7, Math.floor(H / 42));
  const bob = phase === 'speaking' ? Math.sin(t * 0.014) * 2.5 : Math.sin(t * 0.004) * 2;

  ctx.save();
  // 1. 专属纯黑舞台中央：小橘子半身像素猫（零背景干扰）
  const y0 = cy + bob;
  const bodyCol = '#cfd8dc', darkCol = '#90a4ae', earIn = '#ffab91', scarf = '#ff5252';
  // 身体与红围巾
  ctx.fillStyle = bodyCol; ctx.fillRect(cx - u * 4, y0 + u * 2, u * 8, u * 3.5);
  ctx.fillStyle = darkCol; ctx.fillRect(cx + u * 1, y0 + u * 2, u * 3, u * 3.5);
  ctx.fillStyle = scarf; ctx.fillRect(cx - u * 4.5, y0 + u * 1.2, u * 9, u * 1.3);
  ctx.fillRect(cx + u * 2.5, y0 + u * 2.2, u * 1.4, u * 2.3);
  // 头部与猫耳
  ctx.fillStyle = bodyCol; ctx.fillRect(cx - u * 4.5, y0 - u * 4.2, u * 9, u * 5.4);
  ctx.fillRect(cx - u * 4.5, y0 - u * 5.7, u * 1.8, u * 1.5);
  ctx.fillRect(cx + u * 2.7, y0 - u * 5.7, u * 1.8, u * 1.5);
  ctx.fillStyle = earIn;
  ctx.fillRect(cx - u * 3.9, y0 - u * 4.9, u * 1.0, u * 1.0);
  ctx.fillRect(cx + u * 2.9, y0 - u * 4.9, u * 1.0, u * 1.0);

  // 表情随状态切换
  if (phase === 'listening') {
    // 倾听：青色发光大眼 + 两侧声波弧线
    ctx.shadowColor = '#29e3ff'; ctx.shadowBlur = 14;
    ctx.fillStyle = '#29e3ff';
    ctx.fillRect(cx - u * 3.1, y0 - u * 2.6, u * 1.6, u * 1.6);
    ctx.fillRect(cx + u * 1.5, y0 - u * 2.6, u * 1.6, u * 1.6);
    ctx.shadowBlur = 0;
    ctx.fillStyle = '#030c18';
    ctx.fillRect(cx - u * 2.5, y0 - u * 2.0, u * 0.7, u * 0.7);
    ctx.fillRect(cx + u * 1.9, y0 - u * 2.0, u * 0.7, u * 0.7);
    // 声波环
    for (let i = 1; i <= 2; i++) {
      const p = ((t * 0.0016 + i * 0.5) % 1);
      ctx.strokeStyle = `rgba(41, 227, 255, ${(1 - p) * 0.65})`;
      ctx.lineWidth = 2;
      const r = u * (5.2 + p * 3.8);
      ctx.beginPath(); ctx.arc(cx, y0 - u * 1.5, r, -0.55, 0.55); ctx.stroke();
      ctx.beginPath(); ctx.arc(cx, y0 - u * 1.5, r, Math.PI - 0.55, Math.PI + 0.55); ctx.stroke();
    }
  } else if (phase === 'thinking') {
    // 思考：眼睛看上方 + 头顶 3 个跳动琥珀思考点
    ctx.shadowColor = '#f59e0b'; ctx.shadowBlur = 12;
    ctx.fillStyle = '#fbbf24';
    ctx.fillRect(cx - u * 3.1, y0 - u * 2.6, u * 1.6, u * 1.6);
    ctx.fillRect(cx + u * 1.5, y0 - u * 2.6, u * 1.6, u * 1.6);
    ctx.shadowBlur = 0;
    ctx.fillStyle = '#030c18';
    ctx.fillRect(cx - u * 2.5, y0 - u * 2.5, u * 0.7, u * 0.7);
    ctx.fillRect(cx + u * 1.9, y0 - u * 2.5, u * 0.7, u * 0.7);
    for (let i = 0; i < 3; i++) {
      const jump = Math.max(0, Math.sin(t * 0.008 - i * 0.9)) * 7;
      ctx.fillStyle = '#fbbf24';
      ctx.beginPath();
      ctx.arc(cx + (i - 1) * 16, y0 - u * 6.8 - jump, 4, 0, Math.PI * 2);
      ctx.fill();
    }
  } else {
    // 说话：暖金笑眼 + 动态张合小粉嘴
    ctx.shadowColor = '#f59e0b'; ctx.shadowBlur = 12;
    ctx.fillStyle = '#fbbf24';
    ctx.fillRect(cx - u * 3.1, y0 - u * 2.4, u * 1.6, u * 1.2);
    ctx.fillRect(cx + u * 1.5, y0 - u * 2.4, u * 1.6, u * 1.2);
    ctx.shadowBlur = 0;
  }

  // 鼻子 + 说话动态张嘴
  ctx.fillStyle = '#ff8a80';
  ctx.fillRect(cx - u * 0.5, y0 - u * 1.0, u, u * 0.7);
  if (phase === 'speaking') {
    const openH = u * (0.35 + Math.abs(Math.sin(t * 0.022)) * 0.95);
    ctx.fillStyle = '#fb7185';
    ctx.fillRect(cx - u * 0.75, y0 + u * 0.05, u * 1.5, openH);
  }

  // 2. 独立下方字幕区（居中自动换行，绝不和页面/猫咪重叠）
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  if (phase === 'listening' || phase === 'thinking') {
    const col = phase === 'listening' ? '#29e3ff' : '#fbbf24';
    const label = (V.text && V.text.trim()) ? V.text.trim() : (phase === 'listening' ? '我在听，请说…' : '小橘子思考中…');
    ctx.fillStyle = col;
    ctx.font = '600 18px -apple-system, BlinkMacSystemFont, "PingFang SC", sans-serif';
    ctx.fillText(label, cx, H * 0.74);
  } else if (V.text) {
    ctx.font = '500 17px -apple-system, BlinkMacSystemFont, "PingFang SC", sans-serif';
    const lines = wrapVoiceLines(V.text, Math.min(620, W - 80), 3);
    const startY = H * 0.74 - ((lines.length - 1) * 26) * 0.5;
    ctx.fillStyle = '#fef3c7';
    lines.forEach((ln, idx) => ctx.fillText(ln, cx, startY + idx * 26));
  }
  ctx.restore();
}

// ===== 小橘子音乐播放纯黑 OLED 舞台（左侧/上方戴耳机猫眼 + 右侧/下方曲目/频谱/触控） =====
let M = { state: 'stopped', title: '', artist: '', album: '', duration: 0, elapsed: 0, index: 0, queue_len: 0, lyrics: [], has_cover: false, cover_id: 0, ts: 0 };
let musicBtns = [];
let coverImg = new Image();
let loadedCoverId = 0;
let coverReady = false;
coverImg.onload = () => { coverReady = true; };
coverImg.onerror = () => { coverReady = false; };

async function fetchMusicState() {
  try {
    const j = await (await fetch('/api/music_state', { cache: 'no-store' })).json();
    if (j && j.state) {
      M = j;
      if (j.has_cover && j.cover_id && j.cover_id !== loadedCoverId) {
        loadedCoverId = j.cover_id;
        coverReady = false;
        coverImg.src = '/api/music_cover?v=' + encodeURIComponent(j.cover_id);
      } else if (!j.has_cover) {
        loadedCoverId = 0;
        coverReady = false;
      }
    }
  } catch (e) {}
}
setInterval(fetchMusicState, 900);
fetchMusicState();

function isMusicStageActive() {
  return M.state === 'playing' || M.state === 'paused' || M.state === 'voice_paused';
}

function sendMusicCmd(action) {
  if (action === 'pause') M.state = 'paused';
  else if (action === 'resume') { M.state = 'playing'; M.ts = Date.now() / 1000; }
  else if (action === 'stop') M.state = 'stopped';
  fetch('/api/music_cmd', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ action }),
  }).catch(() => {});
}

function fmtSec(sec) {
  const s = Math.max(0, Math.floor(sec || 0));
  return String(Math.floor(s / 60)).padStart(2, '0') + ':' + String(s % 60).padStart(2, '0');
}

function findLyricIndex(lyrics, elapsedSec) {
  if (!Array.isArray(lyrics) || !lyrics.length) return -1;
  let idx = -1;
  for (let i = 0; i < lyrics.length; i++) {
    if (Number(lyrics[i][0]) <= elapsedSec + 0.15) idx = i;
    else break;
  }
  return idx;
}

function drawHeadphoneEyes(cx, cy, u, isPlaying, t) {
  const bob = isPlaying ? Math.sin(t * 0.0065) * (u * 0.35) : Math.sin(t * 0.0025) * (u * 0.15);
  const cy0 = cy + bob;
  const pulse = isPlaying ? (0.55 + 0.45 * Math.sin(t * 0.009)) : 0.2;

  ctx.save();
  // 1. 像素耳机头梁（弧形发箍）
  ctx.strokeStyle = '#ff8a3d';
  ctx.lineWidth = Math.max(4, u * 0.78);
  ctx.lineCap = 'round';
  ctx.shadowColor = '#ff8a3d';
  ctx.shadowBlur = isPlaying ? 10 * pulse : 3;
  ctx.beginPath();
  ctx.arc(cx, cy0 - u * 0.2, u * 5.6, Math.PI * 1.07, Math.PI * 1.93);
  ctx.stroke();

  ctx.shadowBlur = 0;
  ctx.strokeStyle = '#ffd8a8';
  ctx.lineWidth = Math.max(2, u * 0.22);
  ctx.beginPath();
  ctx.arc(cx, cy0 - u * 0.2, u * 5.8, Math.PI * 1.2, Math.PI * 1.8);
  ctx.stroke();

  // 2. 左右发光耳罩
  for (const side of [-1, 1]) {
    const ex = cx + side * u * 5.8 - u * 0.8;
    const ey = cy0 - u * 1.7;
    ctx.fillStyle = '#181e29';
    ctx.fillRect(ex, ey, u * 1.6, u * 3.4);
    ctx.strokeStyle = isPlaying ? '#ff8a3d' : '#64748b';
    ctx.lineWidth = 2;
    ctx.strokeRect(ex, ey, u * 1.6, u * 3.4);
    // 耳罩中心律动光条
    ctx.fillStyle = isPlaying ? `rgba(41, 227, 255, ${0.45 + 0.55 * pulse})` : '#475569';
    ctx.fillRect(ex + u * 0.45, ey + u * 0.8, u * 0.7, u * 1.8);
  }

  // 3. 中间小橘子的大眼睛（听歌摇摆 + 偶尔眨眼）
  const blink = (t % 3800) > 3680;
  const eyeCol = isPlaying ? '#29e3ff' : '#fbbf24';
  const eyeW = u * 1.95;
  const eyeH = (!isPlaying || blink) ? u * 0.55 : u * 2.05;
  const eyeY = cy0 - eyeH * 0.5 - u * 0.35;
  const lookX = isPlaying ? Math.sin(t * 0.0022) * (u * 0.28) : 0;

  ctx.shadowColor = eyeCol;
  ctx.shadowBlur = isPlaying ? 16 : 8;
  ctx.fillStyle = eyeCol;
  ctx.fillRect(cx - u * 3.1, eyeY, eyeW, eyeH);
  ctx.fillRect(cx + u * 1.15, eyeY, eyeW, eyeH);
  ctx.shadowBlur = 0;

  if (isPlaying && !blink) {
    ctx.fillStyle = '#030c18';
    ctx.fillRect(cx - u * 2.4 + lookX, eyeY + u * 0.5, u * 0.75, u * 0.85);
    ctx.fillRect(cx + u * 1.85 + lookX, eyeY + u * 0.5, u * 0.75, u * 0.85);
    ctx.fillStyle = '#ffffff';
    ctx.fillRect(cx - u * 2.85, eyeY + u * 0.25, u * 0.42, u * 0.42);
    ctx.fillRect(cx + u * 1.4, eyeY + u * 0.25, u * 0.42, u * 0.42);
  }

  // 4. 小粉鼻 + 轻哼小嘴
  ctx.fillStyle = '#ff8a80';
  ctx.fillRect(cx - u * 0.45, cy0 + u * 1.35, u * 0.9, u * 0.55);
  if (isPlaying) {
    ctx.fillStyle = '#fb7185';
    const mw = u * (0.6 + 0.3 * Math.abs(Math.sin(t * 0.01)));
    ctx.fillRect(cx - mw * 0.5, cy0 + u * 2.05, mw, u * 0.45);
  }

  // 5. 飘浮像素音符
  if (isPlaying) {
    const notes = ['♪', '♫', '♪'];
    ctx.font = `700 ${Math.round(u * 1.5)}px -apple-system, sans-serif`;
    ctx.textAlign = 'center';
    for (let i = 0; i < 3; i++) {
      const p = ((t * 0.00055 + i * 0.33) % 1);
      const nx = cx + (i - 1) * u * 3.8 + Math.sin(t * 0.004 + i) * u * 0.6;
      const ny = cy0 - u * (5.8 + p * 3.6);
      ctx.fillStyle = i % 2 === 0 ? `rgba(255, 138, 61, ${1 - p})` : `rgba(41, 227, 255, ${1 - p})`;
      ctx.fillText(notes[i], nx, ny);
    }
  }
  ctx.restore();
}

function drawRoundedCover(cx, top, size, isPlaying) {
  const x = cx - size * 0.5;
  const r = Math.max(10, size * 0.08);
  ctx.save();
  ctx.shadowColor = isPlaying ? '#ff8a3d' : '#334155';
  ctx.shadowBlur = isPlaying ? 18 : 6;
  ctx.beginPath();
  ctx.moveTo(x + r, top);
  ctx.arcTo(x + size, top, x + size, top + size, r);
  ctx.arcTo(x + size, top + size, x, top + size, r);
  ctx.arcTo(x, top + size, x, top, r);
  ctx.arcTo(x, top, x + size, top, r);
  ctx.closePath();
  ctx.fillStyle = '#0f172a';
  ctx.fill();
  ctx.shadowBlur = 0;
  ctx.save();
  ctx.clip();
  ctx.drawImage(coverImg, x, top, size, size);
  ctx.restore();
  ctx.strokeStyle = isPlaying ? 'rgba(255,138,61,0.65)' : 'rgba(148,163,184,0.3)';
  ctx.lineWidth = 1.5;
  ctx.stroke();
  ctx.restore();
}

function drawMusicIcon(type, cx, cy, s, primary) {
  ctx.save();
  if (primary) {
    ctx.fillStyle = 'rgba(255,255,255,0.06)';
    ctx.strokeStyle = 'rgba(255,255,255,0.20)';
    ctx.lineWidth = 1.5;
    ctx.beginPath();
    ctx.arc(cx, cy, s * 1.45, 0, Math.PI * 2);
    ctx.fill();
    ctx.stroke();
  }
  ctx.fillStyle = primary ? '#f8fafc' : (type === 'stop' ? '#64748b' : '#cbd5e1');
  if (type === 'pause') {
    const bw = s * 0.28, bh = s * 1.05, gap = s * 0.28;
    ctx.fillRect(cx - gap * 0.5 - bw, cy - bh * 0.5, bw, bh);
    ctx.fillRect(cx + gap * 0.5, cy - bh * 0.5, bw, bh);
  } else if (type === 'resume') {
    const r = s * 0.62;
    ctx.beginPath();
    ctx.moveTo(cx - r * 0.55, cy - r * 0.9);
    ctx.lineTo(cx + r * 0.95, cy);
    ctx.lineTo(cx - r * 0.55, cy + r * 0.9);
    ctx.closePath();
    ctx.fill();
  } else if (type === 'prev') {
    const h = s * 0.85, barW = s * 0.18;
    ctx.fillRect(cx - s * 0.55, cy - h * 0.5, barW, h);
    ctx.beginPath();
    ctx.moveTo(cx - s * 0.25, cy);
    ctx.lineTo(cx + s * 0.55, cy - h * 0.5);
    ctx.lineTo(cx + s * 0.55, cy + h * 0.5);
    ctx.closePath();
    ctx.fill();
  } else if (type === 'next') {
    const h = s * 0.85, barW = s * 0.18;
    ctx.fillRect(cx + s * 0.37, cy - h * 0.5, barW, h);
    ctx.beginPath();
    ctx.moveTo(cx + s * 0.25, cy);
    ctx.lineTo(cx - s * 0.55, cy - h * 0.5);
    ctx.lineTo(cx - s * 0.55, cy + h * 0.5);
    ctx.closePath();
    ctx.fill();
  } else if (type === 'stop') {
    const sz = s * 0.72;
    ctx.fillRect(cx - sz * 0.5, cy - sz * 0.5, sz, sz);
  }
  ctx.restore();
}

let lastLyricKey = '';
let lyricSwitchT = 0;

function drawTopLyrics(M, elapsed, W, H, driftX, driftY, t) {
  if (!Array.isArray(M.lyrics) || !M.lyrics.length) return;
  const lIdx = findLyricIndex(M.lyrics, elapsed);
  const curTxt = lIdx >= 0 ? String(M.lyrics[lIdx][1] || '') : '♪ ♪ ♪';
  const prevTxt = lIdx > 0 ? String(M.lyrics[lIdx - 1][1] || '') : '';
  const nextTxt = (lIdx + 1 < M.lyrics.length) ? String(M.lyrics[lIdx + 1][1] || '') : '';

  const key = (M.title || '') + '|' + lIdx;
  if (key !== lastLyricKey) {
    lastLyricKey = key;
    lyricSwitchT = t;
  }
  const p = Math.min(1, Math.max(0, (t - lyricSwitchT) / 360));
  const ease = 1 - Math.pow(1 - p, 3);
  const slideY = (1 - ease) * 16;

  const cx = W * 0.5 + driftX;
  const topY = (W >= H ? Math.max(24, H * 0.08) : Math.max(36, H * 0.055)) + driftY;
  const maxW = Math.min(W * 0.86, 680);

  ctx.save();
  ctx.beginPath();
  ctx.rect(0, topY - 18, W, 56);
  ctx.clip();
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';

  if (p < 1 && prevTxt) {
    ctx.globalAlpha = (1 - ease) * 0.55;
    ctx.font = '500 14px -apple-system, BlinkMacSystemFont, "PingFang SC", sans-serif';
    ctx.fillStyle = '#94a3b8';
    ctx.fillText(wrapVoiceLines(prevTxt, maxW, 1)[0] || '', cx, topY - 16 * ease);
  }

  ctx.globalAlpha = 0.25 + 0.75 * ease;
  ctx.font = '600 16px -apple-system, BlinkMacSystemFont, "PingFang SC", sans-serif';
  ctx.fillStyle = '#fef3c7';
  ctx.fillText(wrapVoiceLines(curTxt, maxW, 1)[0] || '', cx, topY + slideY);

  if (nextTxt) {
    ctx.globalAlpha = 0.55;
    ctx.font = '400 12px -apple-system, BlinkMacSystemFont, "PingFang SC", sans-serif';
    ctx.fillStyle = '#64748b';
    ctx.fillText(wrapVoiceLines(nextTxt, maxW, 1)[0] || '', cx, topY + 21 + slideY * 0.6);
  }
  ctx.restore();
}

function drawMusicStage(t) {
  const isPlaying = M.state === 'playing';
  const driftX = Math.sin(t * 0.00018) * 10;
  const driftY = Math.cos(t * 0.00013) * 6;
  const landscape = W >= H;
  musicBtns = [];

  ctx.save();
  // 计算实时进度
  const nowSec = Date.now() / 1000;
  const dur = Math.max(0, Number(M.duration) || 0);
  let elapsed = Math.max(0, Number(M.elapsed) || 0);
  if (isPlaying && M.ts) elapsed += Math.max(0, nowSec - Number(M.ts));
  if (dur > 0) elapsed = Math.min(dur, elapsed);
  const ratio = dur > 0 ? clamp01(elapsed / dur) : 0;

  const hasLyrics = Array.isArray(M.lyrics) && M.lyrics.length > 0;
  if (hasLyrics) {
    drawTopLyrics(M, elapsed, W, H, driftX, driftY, t);
  }

  if (landscape) {
    const u = Math.max(7, Math.floor(H / 34));
    const lcx = W * 0.25 + driftX;
    if (M.has_cover && coverReady) {
      const covSize = Math.min(H * 0.48, W * 0.27);
      const covTop = (H - covSize) * 0.5 + H * 0.04 + driftY;
      drawRoundedCover(lcx, covTop, covSize, isPlaying);
      drawHeadphoneEyes(lcx, covTop - u * 1.1, Math.max(5.2, u * 0.65), isPlaying, t);
    } else {
      drawHeadphoneEyes(lcx, H * 0.50 + driftY, u, isPlaying, t);
    }

    const rx = W * 0.47 + driftX;
    const rw = W * 0.47;
    ctx.font = '700 23px -apple-system, BlinkMacSystemFont, "PingFang SC", sans-serif';
    const titleLines = wrapVoiceLines(M.title || '未知曲目', rw, 2);
    const maxBh = Math.min(46, Math.max(24, H * 0.13));
    const safeTop = hasLyrics ? (Math.max(24, H * 0.08) + 36) : 12;
    const blockH = 7 + 32 + (titleLines.length * 29 + 6) + 28 + maxBh + 22 + 46 + 20;
    const centerY = hasLyrics ? (safeTop + H - 10) * 0.5 : H * 0.5;
    let y = Math.max(safeTop + 10, centerY - blockH * 0.5 + 7) + driftY;

    ctx.textAlign = 'left';
    ctx.textBaseline = 'middle';
    ctx.font = '700 13px -apple-system, BlinkMacSystemFont, "PingFang SC", sans-serif';
    ctx.fillStyle = isPlaying ? '#ff8a3d' : '#94a3b8';
    const qInfo = M.queue_len ? `  ${M.index || 1} / ${M.queue_len}` : '';
    ctx.fillText((isPlaying ? '♪ NOW PLAYING' : '⏸ PAUSED') + qInfo, rx, y);

    y += 32;
    ctx.font = '700 23px -apple-system, BlinkMacSystemFont, "PingFang SC", sans-serif';
    ctx.fillStyle = '#f8fafc';
    titleLines.forEach((ln, idx) => ctx.fillText(ln, rx, y + idx * 29));
    y += titleLines.length * 29 + 6;

    ctx.font = '500 15px -apple-system, BlinkMacSystemFont, "PingFang SC", sans-serif';
    ctx.fillStyle = '#94a3b8';
    const sub = [M.artist, M.album].filter(Boolean).join(' · ') || 'XiaoJu Music';
    const subLines = wrapVoiceLines(sub, rw, 1);
    ctx.fillText(subLines[0] || '', rx, y);
    y += 28;

    // 18 根律动频谱柱（歌词独立置于顶部居中滚动，不占用频谱区域）
    const bars = 18;
    const gap = 4;
    const bw = Math.max(6, Math.floor((rw - (bars - 1) * gap) / bars));
    const baseY = y + maxBh;
    for (let i = 0; i < bars; i++) {
      const wave = isPlaying
        ? (0.22 + 0.78 * Math.abs(Math.sin(t * 0.0085 + i * 0.65) * Math.cos(t * 0.0038 + i * 0.35)))
        : 0.14;
      const bh = Math.max(4, maxBh * wave);
      ctx.fillStyle = i % 3 === 0 ? '#29e3ff' : '#ff8a3d';
      ctx.fillRect(rx + i * (bw + gap), baseY - bh, bw, bh);
    }
    y = baseY + 22;

    // 进度条
    ctx.fillStyle = '#1e293b';
    ctx.fillRect(rx, y, rw, 4);
    ctx.fillStyle = '#ff8a3d';
    ctx.fillRect(rx, y, rw * ratio, 4);
    ctx.fillStyle = '#94a3b8';
    ctx.font = '500 12px ui-monospace, SFMono-Regular, monospace';
    ctx.fillText(fmtSec(elapsed), rx, y + 16);
    ctx.textAlign = 'right';
    ctx.fillText(dur > 0 ? fmtSec(dur) : '--:--', rx + rw, y + 16);
    y += 46;

    // 4 个极简纯矢量触控按键（无 Emoji、无刺眼橙圈）
    const acts = [
      { action: 'prev' },
      { action: isPlaying ? 'pause' : 'resume', primary: true },
      { action: 'next' },
      { action: 'stop' },
    ];
    const step = rw / acts.length;
    acts.forEach((b, idx) => {
      const bx = rx + step * (idx + 0.5);
      const by = y;
      drawMusicIcon(b.action, bx, by, b.primary ? 14 : 13, !!b.primary);
      musicBtns.push({ x: bx - 30, y: by - 28, w: 60, h: 56, action: b.action });
    });
  } else {
    // 竖屏布局
    const u = Math.max(7, Math.floor(W / 32));
    const pcx = W * 0.5 + driftX;
    if (M.has_cover && coverReady) {
      const covSize = Math.min(W * 0.42, H * 0.22);
      const covTop = (hasLyrics ? H * 0.18 : H * 0.16) + driftY;
      drawRoundedCover(pcx, covTop, covSize, isPlaying);
      drawHeadphoneEyes(pcx, covTop - u * 0.9, Math.max(5.0, u * 0.60), isPlaying, t);
    } else {
      drawHeadphoneEyes(pcx, (hasLyrics ? H * 0.28 : H * 0.26) + driftY, u, isPlaying, t);
    }

    const rw = Math.min(W - 48, 360);
    const rx = (W - rw) * 0.5 + driftX;
    let y = H * 0.48 + driftY;

    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.font = '700 13px -apple-system, sans-serif';
    ctx.fillStyle = isPlaying ? '#ff8a3d' : '#94a3b8';
    const qInfo = M.queue_len ? `  ${M.index || 1} / ${M.queue_len}` : '';
    ctx.fillText((isPlaying ? '♪ NOW PLAYING' : '⏸ PAUSED') + qInfo, W * 0.5 + driftX, y);

    y += 30;
    ctx.font = '700 22px -apple-system, BlinkMacSystemFont, "PingFang SC", sans-serif';
    ctx.fillStyle = '#f8fafc';
    const titleLines = wrapVoiceLines(M.title || '未知曲目', rw, 2);
    titleLines.forEach((ln, idx) => ctx.fillText(ln, W * 0.5 + driftX, y + idx * 28));
    y += titleLines.length * 28 + 6;

    ctx.font = '500 14px -apple-system, sans-serif';
    ctx.fillStyle = '#94a3b8';
    const sub = [M.artist, M.album].filter(Boolean).join(' · ') || 'XiaoJu Music';
    ctx.fillText(wrapVoiceLines(sub, rw, 1)[0] || '', W * 0.5 + driftX, y);
    y += 28;

    const bars = 16;
    const gap = 5;
    const bw = Math.max(6, Math.floor((rw - (bars - 1) * gap) / bars));
    const maxBh = 36;
    const baseY = y + maxBh;
    for (let i = 0; i < bars; i++) {
      const wave = isPlaying
        ? (0.22 + 0.78 * Math.abs(Math.sin(t * 0.0085 + i * 0.65) * Math.cos(t * 0.0038 + i * 0.35)))
        : 0.14;
      const bh = Math.max(4, maxBh * wave);
      ctx.fillStyle = i % 3 === 0 ? '#29e3ff' : '#ff8a3d';
      ctx.fillRect(rx + i * (bw + gap), baseY - bh, bw, bh);
    }
    y = baseY + 22;

    ctx.fillStyle = '#1e293b';
    ctx.fillRect(rx, y, rw, 4);
    ctx.fillStyle = '#ff8a3d';
    ctx.fillRect(rx, y, rw * ratio, 4);
    ctx.fillStyle = '#94a3b8';
    ctx.font = '500 12px ui-monospace, monospace';
    ctx.textAlign = 'left';
    ctx.fillText(fmtSec(elapsed), rx, y + 16);
    ctx.textAlign = 'right';
    ctx.fillText(dur > 0 ? fmtSec(dur) : '--:--', rx + rw, y + 16);
    y += 52;

    const acts = [
      { action: 'prev' },
      { action: isPlaying ? 'pause' : 'resume', primary: true },
      { action: 'next' },
      { action: 'stop' },
    ];
    const step = rw / acts.length;
    acts.forEach((b, idx) => {
      const bx = rx + step * (idx + 0.5);
      const by = y;
      drawMusicIcon(b.action, bx, by, b.primary ? 15 : 14, !!b.primary);
      musicBtns.push({ x: bx - 32, y: by - 30, w: 64, h: 60, action: b.action });
    });
  }
  ctx.restore();
}

// ===== 一镜到底连续动画引擎（猫眼 -> 显形大猫 -> 缩小 -> 跑到右边 -> 拉出监控屏）=====
const IDLE_LOCK_MS = 45000;
const PAGE_CYCLE_MS = 12000;
const params = new URLSearchParams(location.search);
const urlView = params.get('view');
const urlPage = params.get('page');
const forceWeather = params.get('weather');
const forcePhase = params.get('phase');
const demoMode = params.get('demo');
if (demoMode === 'hydrate') { hydrateActive = true; P.seated_min = 60; }
if (demoMode === 'voice') {
  V = { phase: 'speaking', text: '喵～今天室外多云 22°C，电脑负载很轻松，记得多喝水哦。', utterance_id: 999, ts: Date.now()/1000 };
  voiceSubHideAt = performance.now() + 600000;
}
if (demoMode === 'music') {
  M = {
    state: 'playing',
    title: '秦皇岛',
    artist: '万能青年旅店',
    album: '万能青年旅店',
    duration: 485,
    elapsed: 68,
    index: 1,
    queue_len: 9,
    lyrics: [
      [60, '站在能分割世界的桥'],
      [67, '还是看不清 在那些时刻'],
      [75, '遮蔽我们 黑暗的心 究竟是什么'],
      [84, '住在我心里孤独的 孤独的海怪 痛苦之王']
    ],
    has_cover: false,
    cover_id: 0,
    ts: Date.now() / 1000
  };
}
let localSeatStart = performance.now();
setInterval(() => {
  if (!P.deep_sleep && !P.hydrate_ts) {
    const mins = Math.floor((performance.now() - localSeatStart) / 60000);
    if (mins >= 60) {
      P.seated_min = mins;
      hydrateActive = true;
      localSeatStart = performance.now();
    }
  }
}, 30000);

// scene: 'eyes' | 'opening'（一镜到底变猫拉出监控） | 'camp' | 'closing'（收回监控变回猫眼）
let scene = (urlView === 'camp') ? 'camp' : 'eyes';
let seqStart = 0;
let seqDur = 3200; // 自动演出 3.4 秒悠闲电影感；手动单点 1.8 秒干脆利落
let autoBrief = false;
let panelPage = urlPage !== null ? (+urlPage % 2) : 0;
let lastPageFlip = performance.now();
let lastInteract = performance.now();
let lastTapT = 0;
let nextAutoShowAt = performance.now() + 600000; // 每 10 分钟自动演一次一镜到底

function easeInOut(x) { return x < 0.5 ? 2*x*x : 1 - Math.pow(-2*x + 2, 2)/2; }
function clamp01(x) { return Math.max(0, Math.min(1, x)); }

function triggerOpenSequence(isAuto) {
  if (scene !== 'eyes') return;
  scene = 'opening';
  seqStart = performance.now();
  seqDur = isAuto ? 5800 : 4200;
  autoBrief = !!isAuto;
  nextAutoShowAt = seqStart + 600000;
}

function triggerCloseSequence() {
  if (scene !== 'camp') return;
  scene = 'closing';
  seqStart = performance.now();
  seqDur = 3600;
}

function wakeToCamp(isAuto = false) { triggerOpenSequence(isAuto); }
function sleepToEyes() { triggerCloseSequence(); }

const ptr = { down: false, x: 0, y: 0, startX: 0, startY: 0 };
function onDown(x, y) { ptr.down = true; ptr.x = ptr.startX = x; ptr.y = ptr.startY = y; }
function onMove(x, y) { if (ptr.down) { ptr.x = x; ptr.y = y; } }
function onUp(x, y) {
  if (!ptr.down) return;
  ptr.down = false;
  const dx = x - ptr.startX, dy = y - ptr.startY;
  if (Math.abs(dx) < 24 && Math.abs(dy) < 24) {
    const now = performance.now();
    const isDouble = (now - lastTapT) < 320;
    lastTapT = now;
    if (hydrateActive) {
      // 点一下屏幕关闭喝水提醒
      hydrateActive = false;
      return;
    }
    if (isMusicStageActive()) {
      for (const b of musicBtns) {
        if (x >= b.x && x <= b.x + b.w && y >= b.y && y <= b.y + b.h) {
          sendMusicCmd(b.action);
          return;
        }
      }
      return;
    }
    if (scene === 'eyes') {
      if (isDouble) {
        wakeFrontCamera(25000);
        eyeWelcomeUntil = now + 1200;
      } else {
        triggerOpenSequence(false);
      }
    } else if (scene === 'camp') {
      lastInteract = now;
      if (isDouble) {
        triggerCloseSequence();
      } else if (x < W * 0.48) {
        petPixelCat();
      } else {
        panelPage = 1 - panelPage;
        lastPageFlip = now;
      }
    }
  } else if (Math.abs(dx) > 90 && Math.abs(dx) > Math.abs(dy) * 1.4) {
    if (isMusicStageActive()) {
      sendMusicCmd(dx < 0 ? 'next' : 'prev');
    } else if (scene === 'eyes') triggerOpenSequence(false);
    else if (scene === 'camp') triggerCloseSequence();
  }
}

function mapPt(cx, cy) {
  return PORTRAIT_ROT ? [PHYS_H - cy, cx] : [cx, cy];
}
let seenTouch = false;
canvas.addEventListener('touchstart', e => { seenTouch = true; const t = e.touches[0]; onDown(...mapPt(t.clientX, t.clientY)); }, { passive: true });
canvas.addEventListener('touchmove', e => { const t = e.touches[0]; onMove(...mapPt(t.clientX, t.clientY)); }, { passive: true });
canvas.addEventListener('touchend', e => { const t = e.changedTouches[0]; onUp(...mapPt(t.clientX, t.clientY)); }, { passive: true });
canvas.addEventListener('mousedown', e => { if (!seenTouch) onDown(...mapPt(e.clientX, e.clientY)); });
canvas.addEventListener('mousemove', e => { if (!seenTouch) onMove(...mapPt(e.clientX, e.clientY)); });
canvas.addEventListener('mouseup', e => { if (!seenTouch) onUp(...mapPt(e.clientX, e.clientY)); });

function nowInfo() {
  const n = new Date();
  const h = n.getHours() + n.getMinutes() / 60;
  let phase = 'night';
  if (h >= 6 && h < 8.5) phase = 'dawn';
  else if (h >= 8.5 && h < 17) phase = 'day';
  else if (h >= 17 && h < 19.25) phase = 'dusk';
  if (forcePhase) phase = forcePhase;
  return {
    hm: String(n.getHours()).padStart(2, '0') + ':' + String(n.getMinutes()).padStart(2, '0'),
    date: `${n.getMonth()+1}月${n.getDate()}日 周${'日一二三四五六'[n.getDay()]}`,
    phase
  };
}

function roundRect(x, y, w, h, r) {
  ctx.beginPath();
  ctx.moveTo(x + r, y); ctx.arcTo(x + w, y, x + w, y + h, r);
  ctx.arcTo(x + w, y + h, x, y + h, r); ctx.arcTo(x, y + h, x, y, r);
  ctx.arcTo(x, y, x + w, y, r); ctx.closePath();
}

// =========================================================================
// 锁屏待机态：纯粹发光电子猫眼
// =========================================================================
let eyeLookX = 0, eyeLookY = 0, eyeTgtX = 0, eyeTgtY = 0, eyeNextLook = 0;
let eyeBlinkAt = 0, eyeNextBlink = 2200, eyeMood = 'idle', eyeMoodUntil = 0;

function drawEyesLockscreen(t, alpha) {
  if (alpha <= 0.01) return;
  const away = !P.present;
  const welcome = t < eyeWelcomeUntil;
  const talking = !!P.talking;

  if (t > eyeMoodUntil) {
    const r = Math.random();
    eyeMood = r < 0.56 ? 'idle' : r < 0.76 ? 'curious' : r < 0.88 ? 'scan' : 'sleepy';
    eyeMoodUntil = t + 3400 + Math.random() * 4400;
  }
  const maxLookX = Math.max(120, W * 0.28);
  const maxLookY = Math.max(50, H * 0.22);
  if (ptr.down && scene === 'eyes') {
    eyeTgtX = Math.max(-maxLookX, Math.min(maxLookX, (ptr.x - W * 0.5) * 0.65));
    eyeTgtY = Math.max(-maxLookY, Math.min(maxLookY, (ptr.y - H * 0.5) * 0.55));
  } else if (camStream && camHasTarget) {
    // 前置摄像头按需开启中：大幅度死死盯住你的脸！
    eyeTgtX = Math.max(-maxLookX, Math.min(maxLookX, camTrackX * 1.25));
    eyeTgtY = Math.max(-maxLookY, Math.min(maxLookY, camTrackY * 1.25));
  } else if (away) {
    eyeTgtX = 0; eyeTgtY = 12;
  } else if (t > eyeNextLook) {
    eyeTgtX = (Math.random() * 2 - 1) * maxLookX;
    eyeTgtY = (Math.random() * 2 - 1) * maxLookY;
    eyeNextLook = t + 1800 + Math.random() * 3200;
  }
  eyeLookX += (eyeTgtX - eyeLookX) * (camStream ? 0.22 : 0.065);
  eyeLookY += (eyeTgtY - eyeLookY) * (camStream ? 0.22 : 0.065);

  if (t > eyeNextBlink) { eyeBlinkAt = t; eyeNextBlink = t + 2400 + Math.random() * 3600; }
  let blink = 1;
  const bt = t - eyeBlinkAt;
  if (bt >= 0 && bt < 180) blink = Math.max(0.05, Math.abs(1 - bt / 90));

  const severe = !D.netOk || !D.pve.ok || !D.svcOk;
  const warn = D.alerts.length > 0;
  const baseCol = severe ? '#ff3b30' : welcome ? '#4dffb5' : (warn ? '#ff9f0a' : '#29e3ff');
  const cx = W * 0.5, cy = H * 0.5;
  const talkBoost = talking ? Math.min(0.16, Math.max(0.03, (P.sound_db + 45) / 160)) : 0;
  const ew = Math.min(W * 0.175, 152) * (1 + talkBoost);
  const eh = Math.min(H * 0.42, 168) * (1 + talkBoost);
  const gap = ew * 1.48;
  const driftX = Math.sin(t * 0.00018) * 18;
  const driftY = Math.cos(t * 0.00023) * 10 + Math.sin(t * 0.0022) * 4;

  ctx.save();
  ctx.globalAlpha = alpha;
  [-1, 1].forEach(side => {
    const normX = Math.max(-1, Math.min(1, eyeLookX / maxLookX));
    const normY = Math.max(-1, Math.min(1, eyeLookY / maxLookY));
    // 3D 侧视透视：往哪边看，那一侧眼睛略微收窄，另一侧略微放大
    const persp = 1 - side * normX * 0.12;
    const ex = cx + side * gap * 0.56 + eyeLookX + driftX;
    const ey = cy + eyeLookY + driftY;
    let w = ew * persp, h = eh * blink * (1 - Math.abs(normX) * 0.06);
    if (away) h *= 0.24;
    else if (eyeMood === 'curious' && !talking && !welcome && !camStream) h *= (side === -1 ? 1.12 : 0.78);
    else if (eyeMood === 'sleepy' && !talking && !welcome && !camStream) h *= 0.45;

    ctx.shadowColor = baseCol; ctx.shadowBlur = talking ? 42 : 32;
    if (!D.netOk || !D.pve.ok) {
      ctx.strokeStyle = baseCol; ctx.lineWidth = 14; ctx.lineCap = 'round';
      const s = ew * 0.34;
      ctx.beginPath();
      ctx.moveTo(ex - s, ey - s); ctx.lineTo(ex + s, ey + s);
      ctx.moveTo(ex + s, ey - s); ctx.lineTo(ex - s, ey + s);
      ctx.stroke();
    } else if (welcome) {
      // 欢迎回到桌面：开心弯弯月牙眼 ^ ^
      ctx.strokeStyle = baseCol; ctx.lineWidth = 16; ctx.lineCap = 'round';
      ctx.beginPath(); ctx.arc(ex, ey + 26, ew * 0.44, Math.PI * 1.14, Math.PI * 1.86); ctx.stroke();
    } else {
      const g = ctx.createLinearGradient(ex, ey - h / 2, ex, ey + h / 2);
      g.addColorStop(0, '#ffffff'); g.addColorStop(0.18, baseCol); g.addColorStop(1, severe ? '#aa1111' : (warn ? '#b35c00' : '#0077cc'));
      ctx.fillStyle = g;
      const rad = Math.min(w * 0.4, h * 0.48);
      roundRect(ex - w / 2, ey - h / 2, w, h, rad); ctx.fill();
      if (h > 36) {
        ctx.save();
        roundRect(ex - w / 2, ey - h / 2, w, h, rad); ctx.clip();
        ctx.shadowBlur = 0;
        ctx.fillStyle = 'rgba(0,0,0,0.14)';
        for (let sy = ey - h / 2; sy < ey + h / 2; sy += 6) ctx.fillRect(ex - w / 2, sy, w, 2);
        if (eyeMood === 'scan' || camStream) {
          ctx.fillStyle = 'rgba(255,255,255,0.55)';
          ctx.fillRect(ex - w / 2, ey - h / 2 + ((t * 0.22) % h), w, 4);
        }
        // 深邃大眼珠（瞳孔）+ 亮白双高光：在发光眼眶里大幅滚动，视线焦点一眼可见！
        const pRadX = w * (camStream ? 0.27 : 0.24);
        const pRadY = h * (camStream ? 0.29 : 0.26);
        const pxOff = normX * (w * 0.32);
        const pyOff = normY * (h * 0.28);
        const pupX = ex + pxOff;
        const pupY = ey + pyOff;

        // 瞳孔深邃内核
        const pg = ctx.createRadialGradient(pupX, pupY, 2, pupX, pupY, Math.max(pRadX, pRadY));
        pg.addColorStop(0, '#02060c');
        pg.addColorStop(0.78, '#041224');
        pg.addColorStop(1, 'rgba(4, 18, 36, 0.2)');
        ctx.fillStyle = pg;
        ctx.beginPath();
        ctx.ellipse(pupX, pupY, pRadX, pRadY, 0, 0, Math.PI * 2);
        ctx.fill();

        // 瞳孔上的灵动双高光点
        ctx.fillStyle = 'rgba(255,255,255,0.92)';
        ctx.beginPath();
        ctx.arc(pupX - pRadX * 0.36, pupY - pRadY * 0.34, Math.max(4, pRadX * 0.28), 0, Math.PI * 2);
        ctx.fill();
        ctx.fillStyle = 'rgba(255,255,255,0.65)';
        ctx.beginPath();
        ctx.arc(pupX + pRadX * 0.26, pupY + pRadY * 0.28, Math.max(2, pRadX * 0.13), 0, Math.PI * 2);
        ctx.fill();
        ctx.restore();
      }
    }
  });

  // 离开桌面打瞌睡时飘出淡淡 Zzz
  if (away && Math.random() < 0.03) {
    zzzList.push({ x: cx + gap * 0.85, y: cy - 35, vy: -0.55, vx: 0.22, life: 1, sz: 14 + Math.random() * 8 });
  }
  for (let i = zzzList.length - 1; i >= 0; i--) {
    const z = zzzList[i];
    z.x += z.vx; z.y += z.vy; z.life -= 0.012;
    if (z.life <= 0) { zzzList.splice(i, 1); continue; }
    ctx.save(); ctx.globalAlpha = alpha * z.life * 0.65;
    ctx.fillStyle = '#5ac8fa'; ctx.font = `600 ${Math.floor(z.sz)}px monospace`;
    ctx.fillText('Z', z.x, z.y); ctx.restore();
  }

  // 按需前置摄像头开启中：右上角一个极小的隐私绿点提示“正在看你”
  if (camStream) {
    ctx.fillStyle = '#32d74b'; ctx.shadowColor = '#32d74b'; ctx.shadowBlur = 8;
    ctx.beginPath(); ctx.arc(W - 22, 22, 4, 0, Math.PI * 2); ctx.fill();
  }
  ctx.restore();
}

// =========================================================================
// 展开监控态：像素小猫营地 + 3 主机全景 / 服务业务详情（两页轮播）
// =========================================================================
const pxStars = Array.from({ length: 34 }, () => ({ x: Math.random(), y: Math.random() * 0.48, ph: Math.random() * 6.28, big: Math.random() < 0.25 }));
const embers = Array.from({ length: 16 }, () => ({ x: 0, y: 0, vx: 0, vy: 0, life: 0 }));
const clouds = [{ x: 0.14, y: 0.16, w: 7, sp: 0.000018 }, { x: 0.56, y: 0.24, w: 6, sp: 0.000012 }, { x: 0.82, y: 0.13, w: 5, sp: 0.000022 }];
const raindrops = Array.from({ length: 42 }, () => ({ x: Math.random(), y: Math.random(), sp: 0.012 + Math.random() * 0.014, len: 8 + Math.random() * 8 }));
const snowflakes = Array.from({ length: 36 }, () => ({ x: Math.random(), y: Math.random(), sp: 0.002 + Math.random() * 0.003, ph: Math.random() * 6.28, sz: Math.random() < 0.4 ? 4 : 2 }));
let shootingStar = { active: false, x: 0, y: 0, vx: 0, vy: 0, life: 0, nextAt: 4000 };
let catHappyUntil = 0;
const catHearts = [];

function petPixelCat() {
  catHappyUntil = performance.now() + 2600;
  for (let i = 0; i < 6; i++) {
    catHearts.push({ x: W * 0.32 + (Math.random() - 0.5) * 44, y: H * 0.50 + (Math.random() - 0.5) * 20, vy: -0.7 - Math.random() * 0.9, life: 1 });
  }
}

function px(x, y, s, col) { ctx.fillStyle = col; ctx.fillRect(Math.floor(x), Math.floor(y), s, s); }
function drawPixelCloud(cx, cy, s, u, col) {
  ctx.fillStyle = col;
  ctx.fillRect(cx, cy, u * s, s * 2);
  ctx.fillRect(cx + s, cy - s, (u - 2) * s, s);
  ctx.fillRect(cx - s, cy + s, (u + 2) * s, s);
}

function drawMiniBar(x, y, w, h, pct, col) {
  ctx.fillStyle = '#151515';
  ctx.fillRect(x, y, w, h);
  ctx.fillStyle = col;
  ctx.fillRect(x, y, Math.max(3, w * Math.min(1, (pct || 0) / 100)), h);
  ctx.fillStyle = '#000';
  for (let k = 10; k < w; k += 10) ctx.fillRect(x + k, y, 2, h);
}

function drawPixelCatCamp(t, alpha) {
  if (alpha <= 0.01) return;
  ctx.save();
  ctx.globalAlpha = alpha;
  // OLED 防烧屏像素微移（每分钟极缓慢在 ±6px 内循环漂移，肉眼无感但彻底防残影）
  const psX = Math.round(Math.sin(t * 0.000105) * 6);
  const psY = Math.round(Math.cos(t * 0.000083) * 5);
  ctx.translate(psX, psY);

  const info = nowInfo();
  const phase = info.phase;
  const wKind = forceWeather || (D.weather && D.weather.kind) || 'clear';
  const isNight = (phase === 'night');
  const s = Math.max(4, Math.floor(Math.min(W / 135, H / 64)));
  const leftW = W * 0.47;
  const gy = Math.floor(H * 0.75);

  // ===== 左侧：真实昼夜 + 实时天气 像素小猫营地 =====
  if (isNight) {
    pxStars.forEach(st => {
      const a = (wKind === 'clear' ? 0.25 : 0.08) + 0.75 * Math.abs(Math.sin(t * 0.0016 + st.ph));
      ctx.fillStyle = `rgba(255,250,210,${a.toFixed(2)})`;
      ctx.fillRect(Math.floor(st.x * leftW), Math.floor(st.y * H), st.big ? 4 : 2, st.big ? 4 : 2);
    });
    if (wKind === 'clear' && !shootingStar.active && t > shootingStar.nextAt) {
      shootingStar = { active: true, x: 40 + Math.random() * (leftW * 0.5), y: 24 + Math.random() * (H * 0.18), vx: 6.5, vy: 2.2, life: 1, nextAt: t + 7000 + Math.random() * 9000 };
    }
    if (shootingStar.active) {
      shootingStar.x += shootingStar.vx; shootingStar.y += shootingStar.vy; shootingStar.life -= 0.03;
      if (shootingStar.life <= 0) shootingStar.active = false;
      else for (let k = 0; k < 6; k++) {
        ctx.fillStyle = `rgba(255,255,220,${(shootingStar.life * (1 - k * 0.16)).toFixed(2)})`;
        ctx.fillRect(Math.floor(shootingStar.x - k * 5), Math.floor(shootingStar.y - k * 1.7), 3, 3);
      }
    }
    const mx = W * 0.08, my = H * 0.15;
    ctx.fillStyle = '#ffe57f'; ctx.beginPath(); ctx.arc(mx, my, 17, 0, Math.PI * 2); ctx.fill();
    ctx.fillStyle = '#000'; ctx.beginPath(); ctx.arc(mx + 8, my - 5, 15, 0, Math.PI * 2); ctx.fill();
  } else {
    const sunX = phase === 'dawn' ? W * 0.10 : (phase === 'dusk' ? W * 0.34 : W * 0.12);
    const sunY = phase === 'day' ? H * 0.16 : H * 0.24;
    const sunCol = phase === 'day' ? '#ffd54f' : (phase === 'dawn' ? '#ffb74d' : '#ff7043');
    const glow = ctx.createRadialGradient(sunX, sunY, 6, sunX, sunY, 54);
    glow.addColorStop(0, phase === 'dusk' ? 'rgba(255,112,67,0.34)' : 'rgba(255,213,79,0.28)');
    glow.addColorStop(1, 'rgba(0,0,0,0)');
    ctx.fillStyle = glow; ctx.beginPath(); ctx.arc(sunX, sunY, 54, 0, Math.PI * 2); ctx.fill();
    ctx.fillStyle = sunCol;
    ctx.fillRect(sunX - s*2, sunY - s*2, s*4, s*4);
    ctx.fillRect(sunX - s*3, sunY - s, s*6, s*2);
    ctx.fillRect(sunX - s, sunY - s*3, s*2, s*6);
    const rayStep = Math.floor(t / 500) % 2;
    for (let i = 0; i < 8; i++) if ((i + rayStep) % 2 === 0) {
      const a = (i * Math.PI) / 4;
      px(sunX + Math.cos(a) * s * 4.2 - s/2, sunY + Math.sin(a) * s * 4.2 - s/2, s, sunCol);
    }
  }

  if (wKind !== 'clear' || !isNight) {
    const cloudCol = wKind === 'rain' ? '#37474f' : (isNight ? '#263238' : '#546e7a');
    for (let i = 0; i < (wKind === 'clear' ? 1 : 3); i++) {
      const cl = clouds[i];
      drawPixelCloud(Math.floor(((cl.x + t * cl.sp) % 1.15 - 0.12) * leftW), Math.floor(cl.y * H), s, cl.w, cloudCol);
    }
  }

  const tentX = Math.floor(W * 0.045);
  for (let row = 0; row < 7; row++) {
    const tw = (row + 1) * 2;
    ctx.fillStyle = (wKind === 'snow' && row === 0) ? '#eceff1' : (row % 2 === 0 ? '#1c2b3a' : '#24374a');
    ctx.fillRect(tentX + (7 - row) * s, gy - (7 - row) * s, tw * s, s);
  }
  ctx.fillStyle = (isNight || wKind === 'rain' || wKind === 'snow') ? '#ffb74d' : '#101820';
  ctx.fillRect(tentX + 6 * s, gy - 3 * s, s * 2, s * 3);

  const treeX = Math.floor(W * 0.39);
  ctx.fillStyle = '#3e2723'; ctx.fillRect(treeX + s * 2, gy - s * 3, s * 2, s * 3);
  for (let row = 0; row < 6; row++) {
    const tw = Math.max(1, 6 - row);
    ctx.fillStyle = (wKind === 'snow' && row >= 4) ? '#cfd8dc' : (row < 3 ? '#14331f' : '#1b472b');
    ctx.fillRect(treeX + (6 - tw) * s * 0.5, gy - (row + 3) * s, tw * s, s);
  }

  ctx.fillStyle = wKind === 'snow' ? '#b0bec5' : '#1f3b22'; ctx.fillRect(20, gy, leftW - 28, 4);
  ctx.fillStyle = wKind === 'snow' ? '#eceff1' : '#2e5932';
  for (let gx = 28; gx < leftW - 18; gx += 22) ctx.fillRect(gx, gy - 3, 3, 3);

  const fx = Math.floor(W * 0.21), fy = gy;
  ctx.fillStyle = '#6d4c41'; ctx.fillRect(fx - s*3, fy - s, s*6, s);
  ctx.fillStyle = '#4e342e'; ctx.fillRect(fx - s*2, fy - s*2, s*4, s);

  if ((isNight || phase === 'dusk' || wKind === 'snow') && wKind !== 'rain') {
    const f = Math.floor(t / 130) % 4;
    const fg = ctx.createRadialGradient(fx, fy - s*4, 2, fx, fy - s*4, s * 15);
    fg.addColorStop(0, 'rgba(255, 130, 0, 0.22)'); fg.addColorStop(1, 'rgba(0, 0, 0, 0)');
    ctx.fillStyle = fg; ctx.beginPath(); ctx.arc(fx, fy - s*4, s * 15, 0, Math.PI * 2); ctx.fill();
    const boost = Math.min(3, Math.floor(D.pve.cpu / 18));
    const flameCols = ['#ff3d00', '#ff9100', '#ffee58'];
    for (let row = 0; row < 5 + boost; row++) {
      const w = Math.max(1, 5 - Math.floor(row * 0.8));
      const jitter = (((row + f) % 3) - 1) * (row > 0 ? 0.5 : 0);
      ctx.fillStyle = flameCols[Math.min(2, Math.floor(row / 1.7))];
      ctx.fillRect(fx - (w * s) / 2 + jitter * s, fy - (row + 2) * s, w * s, s);
    }
    embers.forEach(e => {
      if (e.life <= 0) {
        e.x = fx + (Math.random() - 0.5) * s * 3; e.y = fy - s * 5;
        e.vx = (Math.random() - 0.5) * 0.6; e.vy = -0.6 - Math.random() * 1.1; e.life = 0.6 + Math.random() * 0.6;
      }
      e.x += e.vx + Math.sin(t * 0.005 + e.y * 0.1) * 0.25; e.y += e.vy; e.life -= 0.015;
      ctx.fillStyle = `rgba(255, 190, 60, ${Math.max(0, e.life).toFixed(2)})`;
      ctx.fillRect(Math.floor(e.x), Math.floor(e.y), 3, 3);
    });
  } else {
    for (let k = 0; k < 3; k++) {
      ctx.fillStyle = 'rgba(180,190,200,0.22)';
      ctx.fillRect(Math.floor(fx + Math.sin(t * 0.003 + k) * 5), Math.floor(fy - s * 3 - ((t * 0.02 + k * 14) % 36)), 4, 4);
    }
  }

  const cx = Math.floor(W * 0.30), cy = gy;
  const happy = t < catHappyUntil, tailStep = Math.floor(t / 320) % 3;
  const bodyCol = '#cfd8dc', darkCol = '#90a4ae', earIn = '#ffab91', scarf = '#ff5252';
  ctx.fillStyle = bodyCol; ctx.fillRect(cx, cy - s*4, s*5, s*4);
  ctx.fillStyle = darkCol; ctx.fillRect(cx + s*3, cy - s*4, s*2, s*4);
  px(cx, cy - s, s, '#fff'); px(cx + s*2, cy - s, s, '#fff');
  ctx.fillStyle = scarf; ctx.fillRect(cx - s, cy - s*5, s*6, s); px(cx + s*4, cy - s*4, s, scarf);
  ctx.fillStyle = bodyCol; ctx.fillRect(cx - s, cy - s*9, s*6, s*4);
  px(cx - s, cy - s*10, s, bodyCol); px(cx + s*4, cy - s*10, s, bodyCol);
  px(cx, cy - s*9, s, earIn); px(cx + s*3, cy - s*9, s, earIn);

  const catBlink = (t % 4100) < 150;
  if (happy) { px(cx, cy - s*7, s, '#ff8a80'); px(cx + s*3, cy - s*7, s, '#ff8a80'); }
  else if (!catBlink) { px(cx, cy - s*7, s, '#ffee58'); px(cx + s*3, cy - s*7, s, '#ffee58'); }
  px(cx + s*1.5, cy - s*6, s, '#ff8a80');
  px(cx + s*5, cy - s*2, s, darkCol);
  px(cx + s*6, cy - s*(3 + (tailStep === 1 ? 1 : 0)), s, darkCol);
  px(cx + s*7, cy - s*(4 + (tailStep === 2 ? 1 : 0)), s, bodyCol);

  if (wKind === 'rain') {
    ctx.fillStyle = '#90a4ae'; ctx.fillRect(cx + s*2, cy - s*14, Math.max(2, s*0.5), s*10);
    ctx.fillStyle = '#ff5252';
    ctx.fillRect(cx - s*2, cy - s*13, s*9, s*2); ctx.fillRect(cx - s, cy - s*14, s*7, s); ctx.fillRect(cx + s, cy - s*15, s*3, s);
    ctx.strokeStyle = 'rgba(100, 210, 255, 0.55)'; ctx.lineWidth = 1.5;
    raindrops.forEach(r => {
      r.y += r.sp; r.x -= r.sp * 0.18;
      if (r.y > 0.69) { r.y = 0; r.x = Math.random(); }
      if (r.x < 0) r.x = 1;
      const rxp = 20 + r.x * (leftW - 30), ryp = r.y * H;
      ctx.beginPath(); ctx.moveTo(rxp, ryp); ctx.lineTo(rxp - 2, ryp + r.len); ctx.stroke();
    });
  } else if (wKind === 'snow') {
    snowflakes.forEach(sf => {
      sf.y += sf.sp; if (sf.y > 0.69) { sf.y = 0; sf.x = Math.random(); }
      ctx.fillStyle = 'rgba(235, 245, 255, 0.8)';
      ctx.fillRect(Math.floor(20 + sf.x * (leftW - 30) + Math.sin(t * 0.002 + sf.ph) * 8), Math.floor(sf.y * H), sf.sz, sf.sz);
    });
  }

  for (let i = catHearts.length - 1; i >= 0; i--) {
    const h = catHearts[i]; h.y += h.vy; h.life -= 0.016;
    if (h.life <= 0) { catHearts.splice(i, 1); continue; }
    ctx.save(); ctx.globalAlpha = alpha * h.life; ctx.fillStyle = '#ff6b9d'; ctx.font = '16px monospace';
    ctx.fillText('♥', h.x, h.y); ctx.restore();
  }
  for (let i = noteList.length - 1; i >= 0; i--) {
    const nt = noteList[i]; nt.y += nt.vy; nt.life -= 0.018;
    if (nt.life <= 0) { noteList.splice(i, 1); continue; }
    ctx.save(); ctx.globalAlpha = alpha * nt.life; ctx.fillStyle = '#5ac8fa'; ctx.font = '16px monospace';
    ctx.fillText('♪', nt.x, nt.y); ctx.restore();
  }

  ctx.textAlign = 'left'; ctx.fillStyle = '#ffffff'; ctx.font = '700 54px monospace';
  ctx.fillText(info.hm, 22, gy + 62);
  ctx.fillStyle = '#ffe57f'; ctx.font = '700 14px monospace';
  const wLabel = D.weather && D.weather.label ? `${D.weather.label} ${D.weather.temp_c}°C` : '';
  ctx.fillText(`LV.${D.pve.upDays}  ${happy ? 'MEOW ♥' : wLabel}`, 196, gy + 44);
  ctx.fillStyle = 'rgba(255,255,255,0.48)'; ctx.font = '400 12px monospace';
  ctx.fillText(`${info.date}`, 196, gy + 64);

  // ===== 右侧两页 RPG 监控面板（默认恢复巅峰颜值布局：4条饱满彩色进度条 + 7大服务；点右侧看3主机全景）=====
  const rx = W * 0.49, rw = W * 0.47;

  function rpgBar(label, valText, pct, col, y) {
    ctx.fillStyle = 'rgba(255,255,255,0.88)'; ctx.font = '600 11px monospace';
    ctx.textAlign = 'left'; ctx.fillText(label, rx, y);
    ctx.textAlign = 'right'; ctx.fillStyle = col; ctx.fillText(valText, rx + rw, y);
    ctx.textAlign = 'left';
    const by = y + 5, bh = 10;
    ctx.fillStyle = '#141414'; ctx.fillRect(rx, by, rw, bh);
    ctx.fillStyle = col; ctx.fillRect(rx, by, Math.max(4, rw * Math.min(1, (pct || 0) / 100)), bh);
    ctx.fillStyle = '#000';
    for (let k = 12; k < rw; k += 12) ctx.fillRect(rx + k, by, 2, bh);
  }

  if (panelPage === 0) {
    // ----- PAGE 1（默认黄金颜值版）：4条饱满彩色RPG进度条 + 7大局域网服务业务详情 -----
    const allOk = D.netOk && D.pve.ok && D.svcOk;
    ctx.fillStyle = '#ffe57f'; ctx.font = '700 12px monospace';
    ctx.fillText('★ ' + (D.hostTitle || 'XIAOJU DESK'), rx, 30);
    ctx.textAlign = 'right';
    ctx.fillStyle = allOk ? '#69f0ae' : '#ff5252';
    ctx.fillText((allOk ? 'ALL CLEAR' : 'ALERT!') + '  1/2', rx + rw, 30);
    ctx.textAlign = 'left';

    const focusMs = (D.nets[D.nets.length - 1] && D.nets[D.nets.length - 1].ms) || 0;
    const cpuSub = D.hwPve.cpu_ghz ? `${D.pve.cpu}% · ${D.hwPve.cpu_ghz}GHz · 负载 ${(D.hwPve.load1 ?? 0).toFixed(2)}` : `${D.pve.cpu}% · 负载 ${(D.hwPve.load1 ?? 0).toFixed(2)}`;
    rpgBar('CPU', cpuSub, D.pve.cpu, '#4fc3f7', 56);
    rpgBar('MEM', `${D.pve.mem}% · ${D.pve.memUsed}/${D.pve.memTot} GB`, D.pve.mem, '#ce93d8', 92);
    if (D.hwPve.cpu_temp != null) {
      rpgBar('TEMP', `CPU ${D.hwPve.cpu_temp}°C` + (D.hwPve.nvme_temp != null ? ` · NVMe ${D.hwPve.nvme_temp}°C` : ''), D.hwPve.cpu_temp, D.hwPve.cpu_temp >= 75 ? '#ff5252' : '#69f0ae', 128);
    } else {
      rpgBar('DISK', `${D.pve.stPct}% · 剩余 ${D.pve.freeGb} GB`, D.pve.stPct, D.pve.stPct >= 90 ? '#ff5252' : '#69f0ae', 128);
    }
    const netTxt = D.nets.length ? (D.nets.map(n => `${n.name} ${n.ok ? n.ms : 'X'}`).join(' · ') + ' ms') : 'ONLINE';
    rpgBar('NET', netTxt, Math.min(100, Math.max(8, focusMs * 3)), D.netOk ? '#ffd740' : '#ff5252', 164);

    const upSvcs = D.services.filter(x => x.ok).length;
    ctx.fillStyle = '#ffe57f'; ctx.font = '700 11px monospace';
    ctx.fillText(`♦ LAN SERVICES (${upSvcs}/${D.services.length})`, rx, 206);
    if (D.alerts.length > 0) {
      ctx.textAlign = 'right'; ctx.fillStyle = '#ff5252'; ctx.font = '600 10px monospace';
      ctx.fillText('⚠ ' + D.alerts[0], rx + rw, 206);
      ctx.textAlign = 'left';
    }

    const colW = rw * 0.50;
    D.services.slice(0, 8).forEach((sv, i) => {
      const col = i % 2, row = Math.floor(i / 2);
      const x = rx + col * colW, y = 232 + row * 26;
      ctx.fillStyle = sv.ok ? '#69f0ae' : '#ff5252';
      ctx.fillRect(x, y - 8, 7, 7);
      ctx.fillStyle = sv.ok ? '#fff' : '#ff8a80';
      ctx.font = '500 12px monospace';
      ctx.textAlign = 'left';
      ctx.fillText(sv.name, x + 13, y);
      ctx.textAlign = 'right';
      ctx.fillStyle = sv.ok ? '#5ac8fa' : '#ff5252';
      ctx.font = '400 10px monospace';
      ctx.fillText(sv.ok ? sv.detail : 'DOWN', x + colW - 14, y);
    });

    const vy = H - 16;
    ctx.textAlign = 'left';
    ctx.fillStyle = 'rgba(255,255,255,0.42)';
    ctx.font = '500 10px monospace';
    if (D.vms.length) {
      const vmLine = D.vms.map(v => `${v.status === 'running' ? '●' : '○'}${v.name}${v.status === 'running' ? ' ' + v.cpu + '%' : ''}`).join('   ');
      ctx.fillText(`VMs: ${vmLine}`, rx, vy);
    } else {
      ctx.fillText(`UPTIME: ${D.pve.uptime}  ·  轻点右侧翻页 / 双击回猫眼`, rx, vy);
    }
  } else {
    // ----- PAGE 2: 3 台服务器全景 (PVE .254 + NAS .20 + AI .21) -----
    ctx.fillStyle = '#ffe57f'; ctx.font = '700 12px monospace';
    ctx.fillText('★ HOST OVERVIEW', rx, 30);
    ctx.textAlign = 'right';
    ctx.fillStyle = 'rgba(255,255,255,0.45)';
    ctx.fillText('2/2 · 点此翻页', rx + rw, 30);
    ctx.textAlign = 'left';

    const halfW = rw * 0.48;
    const rowGap = Math.max(82, Math.floor((H - 86) / 3));
    function hostBlock(title, badge, badgeCol, cpu, mem, memTxt, line2, line2Col, y) {
      ctx.fillStyle = '#fff'; ctx.font = '700 13px monospace';
      ctx.textAlign = 'left'; ctx.fillText(title, rx, y);
      ctx.textAlign = 'right'; ctx.fillStyle = badgeCol; ctx.font = '600 11px monospace';
      ctx.fillText(badge, rx + rw, y);
      ctx.textAlign = 'left';

      ctx.fillStyle = 'rgba(255,255,255,0.68)'; ctx.font = '500 11px monospace';
      ctx.fillText(`CPU ${cpu}%`, rx, y + 18);
      drawMiniBar(rx, y + 23, halfW - 6, 10, cpu, '#4fc3f7');

      ctx.fillStyle = 'rgba(255,255,255,0.68)'; ctx.font = '500 11px monospace';
      ctx.fillText(`MEM ${mem}% (${memTxt})`, rx + halfW + 6, y + 18);
      drawMiniBar(rx + halfW + 6, y + 23, halfW - 6, 10, mem, mem >= 90 ? '#ff5252' : '#ce93d8');

      ctx.fillStyle = line2Col || 'rgba(255,255,255,0.58)';
      ctx.font = '400 11px monospace';
      ctx.fillText(line2, rx, y + 50);
    }

    const listHosts = (D.hosts && D.hosts.length) ? D.hosts.slice(0, 3) : [{
      name: D.hwPve.hostname || 'LOCAL HOST',
      badge: `UP ${D.pve.uptime}`,
      ok: true,
      cpu: D.pve.cpu,
      mem_pct: D.pve.mem,
      mem_txt: `${D.pve.memUsed}/${D.pve.memTot}G`,
      detail: `磁盘已用 ${D.pve.stPct}% (剩余 ${D.pve.freeGb}G) · 负载 ${(D.hwPve.load1 ?? 0).toFixed(2)}`
    }];
    listHosts.forEach((h, idx) => {
      hostBlock(
        h.name || `NODE ${idx + 1}`,
        h.badge || (h.ok !== false ? 'ONLINE' : 'OFFLINE'),
        h.ok !== false ? '#69f0ae' : '#ff5252',
        h.cpu ?? 0, h.mem_pct ?? 0, h.mem_txt || '--',
        h.detail || '',
        h.warn ? '#ff5252' : 'rgba(255,255,255,0.65)',
        60 + rowGap * idx
      );
    });

    ctx.textAlign = 'left';
    ctx.fillStyle = D.alerts.length > 0 ? '#ff5252' : '#69f0ae';
    ctx.font = '600 11px monospace';
    ctx.fillText(D.alerts.length > 0 ? ('⚠ ' + D.alerts.join(' · ')) : `✓ ALL ${listHosts.length} NODE(S) HEALTHY`, rx, H - 16);
  }

  ctx.restore();
}

// ===== 100% 统一画风的方块像素猫（与营地里坐在篝火旁的红围巾像素猫完全是同一只！）=====
// 在 scale = 1.0 时，它的像素眼位置正好包裹锁屏大眼睛；缩小到 0.22 时就是营地里的那只像素猫！
function drawContinuousCat(cx, cy, scale, bodyAlpha, t, running, pullingEdgeX) {
  const ew = Math.min(W * 0.175, 152);
  const eh = Math.min(H * 0.42, 168);
  const gap = ew * 1.48;
  const severe = !D.netOk || !D.pve.ok || !D.svcOk;
  const warn = D.alerts.length > 0;
  const baseCol = severe ? '#ff3b30' : (warn ? '#ff9f0a' : '#29e3ff');

  // 像素块基准单位 u：让猫头的 6×4 像素网格正好包住两只大眼睛（间距 gap）
  const u = Math.round(gap * 0.36);

  ctx.save();
  ctx.translate(cx, cy);
  ctx.scale(scale, scale);

  // 1. 纯正方块像素猫轮廓（与营地小猫完全一致的配色与结构！）
  if (bodyAlpha > 0.01) {
    ctx.save();
    ctx.globalAlpha = bodyAlpha;
    const bodyCol = '#cfd8dc', darkCol = '#90a4ae', earIn = '#ffab91', scarf = '#ff5252';
    const tailStep = Math.floor(t / 240) % 3;
    const stepOff = running ? (Math.floor(t / 140) % 2 === 0 ? u * 0.35 : -u * 0.35) : 0;

    // 猫头（6u × 4u，眼睛中心在 y = 0，猫头从 y = -2u 到 +2u）
    ctx.fillStyle = bodyCol;
    ctx.fillRect(-3 * u, -2 * u, 6 * u, 4 * u);
    // 左右方块像素耳朵 + 粉红内耳
    ctx.fillRect(-3 * u, -3 * u, 1.5 * u, u);
    ctx.fillRect(1.5 * u, -3 * u, 1.5 * u, u);
    ctx.fillStyle = earIn;
    ctx.fillRect(-2.5 * u, -2 * u, u, u * 0.75);
    ctx.fillRect(1.5 * u, -2 * u, u, u * 0.75);

    // 标志性方块小红围巾（带右侧垂下来的围巾尾）
    ctx.fillStyle = scarf;
    ctx.fillRect(-3 * u, 2 * u, 6 * u, u);
    ctx.fillRect(1.8 * u, 3 * u, u, u * 1.2);

    // 方块身体（5u × 4u，右侧暗灰阴影）
    ctx.fillStyle = bodyCol;
    ctx.fillRect(-2.5 * u, 3 * u, 5 * u, 3.8 * u);
    ctx.fillStyle = darkCol;
    ctx.fillRect(0.5 * u, 3 * u, 2 * u, 3.8 * u);

    // 两只方块小白爪（跑动时前后交替迈步）
    ctx.fillStyle = '#ffffff';
    ctx.fillRect(-2.4 * u + stepOff, 6 * u, 1.2 * u, u);
    ctx.fillRect(0.8 * u - stepOff, 6 * u, 1.2 * u, u);

    // 方块阶梯尾巴（随节奏摇摆）
    ctx.fillStyle = darkCol;
    ctx.fillRect(2.5 * u, 4.8 * u, u, u);
    ctx.fillRect(3.5 * u, (3.8 - (tailStep === 1 ? 0.6 : 0)) * u, u, u);
    ctx.fillStyle = bodyCol;
    ctx.fillRect(4.5 * u, (2.8 - (tailStep === 2 ? 0.6 : 0)) * u, u, u);

    // 像素小粉鼻
    ctx.fillStyle = '#ff8a80';
    ctx.fillRect(-0.4 * u, 0.9 * u, 0.8 * u, 0.6 * u);
    ctx.restore();
  }

  // 2. 同一双大眼睛（随着 bodyAlpha 显现，圆角大眼平滑变成贴合猫脸的方块像素发光眼！）
  const curEw = ew * (1 - bodyAlpha * 0.36);
  const curEh = eh * (1 - bodyAlpha * 0.36);
  const curGap = gap * (1 - bodyAlpha * 0.14);
  const curRad = Math.max(4, Math.min(curEw * 0.4, curEh * 0.48) * (1 - bodyAlpha * 0.85));

  [-1, 1].forEach(side => {
    const ex = side * curGap * 0.56;
    const ey = -0.1 * u * bodyAlpha;
    const g = ctx.createLinearGradient(ex, ey - curEh / 2, ex, ey + curEh / 2);
    g.addColorStop(0, '#ffffff');
    g.addColorStop(0.2, bodyAlpha > 0.6 ? '#ffee58' : baseCol);
    g.addColorStop(1, bodyAlpha > 0.6 ? '#ffb300' : '#0077cc');
    ctx.fillStyle = g;
    ctx.shadowColor = bodyAlpha > 0.6 ? '#ffee58' : baseCol;
    ctx.shadowBlur = 24 * scale;
    roundRect(ex - curEw / 2, ey - curEh / 2, curEw, curEh, curRad);
    ctx.fill();
    ctx.shadowBlur = 0;

    // 眼内大瞳孔（显形后逐渐淡出成像素暖黄大眼，跑动时朝右看、拉幕布时朝左看）
    const pupAlpha = Math.max(0, 1 - bodyAlpha * 0.75);
    if (pupAlpha > 0.05) {
      ctx.save();
      ctx.globalAlpha = pupAlpha;
      const dir = pullingEdgeX != null ? -1 : (running ? 1 : 0);
      const pupX = ex + dir * curEw * 0.2;
      ctx.fillStyle = '#030c18';
      ctx.beginPath();
      ctx.ellipse(pupX, ey, curEw * 0.25, curEh * 0.27, 0, 0, Math.PI * 2);
      ctx.fill();
      ctx.fillStyle = 'rgba(255,255,255,0.9)';
      ctx.beginPath();
      ctx.arc(pupX - curEw * 0.08, ey - curEh * 0.09, curEw * 0.075, 0, Math.PI * 2);
      ctx.fill();
      ctx.restore();
    }
  });

  ctx.restore();
}

// ===== 久坐 1 小时提醒：像素小猫端着冰蓝水杯蹦出来提醒喝水休息！=====
function drawHydrateAlert(t) {
  const s = Math.max(7, Math.floor(H / 40));
  const hop = Math.abs(Math.sin(t * 0.005)) * s * 1.4;
  const cx = Math.floor(W * 0.30);
  const cy = Math.floor(H * 0.68 - hop);
  const tailStep = Math.floor(t / 260) % 3;

  ctx.save();
  // 像素红围巾小猫
  const bodyCol = '#cfd8dc', darkCol = '#90a4ae', earIn = '#ffab91', scarf = '#ff5252';
  ctx.fillStyle = bodyCol; ctx.fillRect(cx, cy - s*4, s*5, s*4);
  ctx.fillStyle = darkCol; ctx.fillRect(cx + s*3, cy - s*4, s*2, s*4);
  ctx.fillStyle = '#fff'; ctx.fillRect(cx, cy - s, s, s); ctx.fillRect(cx + s*2, cy - s, s, s);
  ctx.fillStyle = scarf; ctx.fillRect(cx - s, cy - s*5, s*6, s); ctx.fillRect(cx + s*4, cy - s*4, s, s);
  ctx.fillStyle = bodyCol; ctx.fillRect(cx - s, cy - s*9, s*6, s*4);
  ctx.fillRect(cx - s, cy - s*10, s, s); ctx.fillRect(cx + s*4, cy - s*10, s, s);
  ctx.fillStyle = earIn; ctx.fillRect(cx, cy - s*9, s, s); ctx.fillRect(cx + s*3, cy - s*9, s, s);
  ctx.fillStyle = '#ffee58'; ctx.fillRect(cx, cy - s*7, s, s); ctx.fillRect(cx + s*3, cy - s*7, s, s);
  ctx.fillStyle = '#ff8a80'; ctx.fillRect(cx + s*1.5, cy - s*6, s, s);
  ctx.fillStyle = darkCol; ctx.fillRect(cx + s*5, cy - s*2, s, s);
  ctx.fillRect(cx + s*6, cy - s*(3 + (tailStep === 1 ? 1 : 0)), s, s);
  ctx.fillStyle = bodyCol; ctx.fillRect(cx + s*7, cy - s*(4 + (tailStep === 2 ? 1 : 0)), s, s);

  // 小猫前面一杯发光像素水杯（带跳动小水滴）
  const wx = cx - s * 4.5, wy = cy - s * 4;
  ctx.fillStyle = '#e1f5fe'; ctx.fillRect(wx, wy, s*3, s*4);
  ctx.fillStyle = '#29b6f6'; ctx.fillRect(wx + s*0.4, wy + s*1.1, s*2.2, s*2.5);
  ctx.fillStyle = '#ffffff'; ctx.fillRect(wx + s*0.7, wy + s*1.5, s*0.5, s*1.2);
  // 向上飘的像素小水珠
  const dy = ((t * 0.03) % 24);
  ctx.fillStyle = '#4fc3f7';
  ctx.fillRect(wx + s, wy - s - dy, 4, 6);

  // 右侧大字温馨提示
  const tx = W * 0.46;
  ctx.textAlign = 'left';
  ctx.fillStyle = '#4fc3f7';
  ctx.font = '700 32px -apple-system, "PingFang SC", sans-serif';
  ctx.fillText('起来喝口水吧 💧', tx, H * 0.42);
  ctx.fillStyle = 'rgba(255,255,255,0.82)';
  ctx.font = '500 18px -apple-system, "PingFang SC", sans-serif';
  ctx.fillText(`你已经连续在桌前坐了 ${Math.max(60, P.seated_min || 60)} 分钟`, tx, H * 0.54);
  ctx.fillStyle = 'rgba(255,255,255,0.42)';
  ctx.font = '400 13px -apple-system, "PingFang SC", sans-serif';
  ctx.fillText('站起来伸个懒腰、远眺一下  ·  轻点屏幕关闭提醒', tx, H * 0.66);
  ctx.restore();
}

// ===== 主循环（电影级一镜到底调度 + 10分钟全黑休息 + 1小时喝水提醒）=====
function loop(t) {
  ctx.fillStyle = '#000000';
  ctx.fillRect(0, 0, W, H);

  // 离开超过 10 分钟：100% 纯黑 OLED 像素全灭休息，人回来瞬间免解锁亮屏！
  if (P.deep_sleep) {
    scene = 'eyes';
    requestAnimationFrame(loop);
    return;
  }

  // 连续久坐满 1 小时：像素小猫端水杯提醒喝水休息
  if (hydrateActive) {
    drawHydrateAlert(t);
    requestAnimationFrame(loop);
    return;
  }

  // 小橘子语音对话专属纯黑舞台（与猫眼/营地彻底分离，绝不重叠）
  if (isVoiceStageActive(t)) {
    drawVoiceStage(t);
    requestAnimationFrame(loop);
    return;
  }

  // 小橘子音乐播放专属纯黑 OLED 舞台（戴耳机大眼 + 频谱 + 进度 + 触控）
  if (isMusicStageActive()) {
    drawMusicStage(t);
    requestAnimationFrame(loop);
    return;
  }

  if (scene === 'eyes') {
    drawEyesLockscreen(t, 1);
    // 人在桌前时，定时自动上演完整“眼睛显形猫 → 缩小 → 跑去右边 → 拉出监控”一镜到底！
    if (P.present && !camStream && t > nextAutoShowAt) {
      triggerOpenSequence(true);
    }
  } else if (scene === 'camp') {
    drawPixelCatCamp(t, 1);
    if ((t - lastInteract) > IDLE_LOCK_MS) {
      triggerCloseSequence();
    } else if ((t - lastPageFlip) > PAGE_CYCLE_MS) {
      panelPage = 1 - panelPage;
      lastPageFlip = t;
    }
  } else if (scene === 'opening' || scene === 'closing') {
    const raw = clamp01((t - seqStart) / seqDur);
    // closing 时直接平滑倒放整段电影！
    const p = scene === 'opening' ? raw : (1 - raw);

    // 4 幕连续分镜时间轴 p ∈ [0, 1]：
    // [0.00 ~ 0.24]: 大眼睛原地不动，周围从纯黑渐显出完整像素猫轮廓 (bodyAlpha 0 -> 1)
    // [0.24 ~ 0.50]: 整只猫平滑缩小 (scale 1.0 -> 0.24) 并落到营地草坪高度
    // [0.50 ~ 0.72]: 小猫迈着小短腿一蹦一跳跑到屏幕最右侧边缘 (x: 0.5W -> 0.90W)
    // [0.72 ~ 1.00]: 小猫抓住屏幕右边缘，把整个像素小猫营地 + Homelab 监控屏从右边拉出来！
    const bodyAlpha = easeInOut(clamp01(p / 0.24));
    const shrinkT = easeInOut(clamp01((p - 0.24) / 0.26));
    const runT = easeInOut(clamp01((p - 0.50) / 0.22));
    const pullT = easeInOut(clamp01((p - 0.72) / 0.28));

    const scale = 1.0 - shrinkT * 0.76; // 1.0 -> 0.24
    const hop = (p > 0.50 && p < 0.72) ? Math.abs(Math.sin(runT * Math.PI * 5)) * 18 : 0;

    let catX = W * 0.5;
    let catY = H * 0.5 + shrinkT * (H * 0.12) - hop;

    if (p >= 0.50 && p < 0.72) {
      catX = W * 0.5 + runT * (W * 0.42);
    } else if (p >= 0.72) {
      // 小猫抓着监控幕布左边缘一起往左拉出来！
      const edgeX = Math.floor((1 - pullT) * W);
      catX = edgeX - 38;
      catY = H * 0.56 + Math.sin(t * 0.025) * 3;

      // 绘制被拉出来的监控屏
      ctx.save();
      ctx.translate(edgeX, 0);
      ctx.fillStyle = '#000000';
      ctx.fillRect(0, 0, W, H);
      ctx.fillStyle = 'rgba(41, 227, 255, 0.35)';
      ctx.fillRect(0, 0, 2, H);
      drawPixelCatCamp(t, 1);
      ctx.restore();

      drawContinuousCat(catX, catY, scale, 1, t, true, edgeX);
    }

    if (p < 0.72) {
      drawContinuousCat(catX, catY, scale, bodyAlpha, t, p >= 0.50, null);
    }

    if (raw >= 1) {
      if (scene === 'opening') {
        scene = 'camp';
        lastPageFlip = t;
        lastInteract = autoBrief ? (t - (IDLE_LOCK_MS - 15000)) : t;
      } else {
        scene = 'eyes';
        nextAutoShowAt = t + 600000;
      }
    }
  }

  requestAnimationFrame(loop);
}
requestAnimationFrame(loop);
</script>
</body>
</html>
"""


def _make_cat_icon(size: int) -> bytes:
    """Pure-Python PNG generator: OLED black icon with two glowing amber cat eyes."""
    rows = []
    for y in range(size):
        row = bytearray([0])  # filter type 0
        ny = y / size
        for x in range(size):
            nx = x / size
            in_left = (0.14 <= nx <= 0.44) and (0.36 <= ny <= 0.64)
            in_right = (0.56 <= nx <= 0.86) and (0.36 <= ny <= 0.64)
            if in_left or in_right:
                cx = 0.29 if in_left else 0.71
                dx = (nx - cx) / 0.08
                dy = (ny - 0.50) / 0.09
                if dx * dx + dy * dy <= 1.0:
                    row.extend((15, 23, 42))   # dark pupil
                else:
                    row.extend((245, 158, 11)) # amber eye
            else:
                row.extend((0, 0, 0))
        rows.append(bytes(row))
    raw = b"".join(rows)

    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(raw, 6))
        + chunk(b"IEND", b"")
    )


ICON_192 = _make_cat_icon(192)
ICON_512 = _make_cat_icon(512)
APP_VER = hashlib.md5(HTML.encode("utf-8")).hexdigest()[:10]
MANIFEST_JSON = json.dumps({
    "name": "XiaoJu Desk",
    "short_name": "XiaoJu Desk",
    "start_url": "/",
    "scope": "/",
    "display": "fullscreen",
    "orientation": "landscape",
    "background_color": "#000000",
    "theme_color": "#000000",
    "icons": [
        {"src": "/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any maskable"},
        {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"},
    ],
}, ensure_ascii=False).encode("utf-8")
SW_JS = b"self.addEventListener('install',e=>self.skipWaiting());self.addEventListener('activate',e=>e.waitUntil(self.clients.claim()));self.addEventListener('fetch',()=>{});\n"

MOBILE_HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no,viewport-fit=cover">
<meta name="theme-color" content="#000000">
<title>小橘子 · 随身中枢</title>
<style>
  :root{--bg:#000000;--card:#111317;--border:#242830;--accent:#ff8a3d;--text:#f2f4f8;--muted:#8a93a2;}
  *{box-sizing:border-box;-webkit-tap-highlight-color:transparent;}
  html,body{margin:0;padding:0;height:100%;background:var(--bg);color:var(--text);font-family:-apple-system,BlinkMacSystemFont,"SF Pro Text","PingFang SC",sans-serif;}
  body{display:flex;flex-direction:column;height:100dvh;overflow:hidden;}
  header{padding:12px 14px 10px;border-bottom:1px solid var(--border);display:flex;align-items:center;justify-content:space-between;gap:8px;flex-shrink:0;}
  .brand{display:flex;align-items:center;gap:8px;font-weight:700;font-size:15px;}
  .dot{width:8px;height:8px;border-radius:50%;background:#555;display:inline-block;}
  .dot.on{background:#34d399;box-shadow:0 0 8px #34d399;}
  .meta{font-size:11px;color:var(--muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;}
  .tools{display:flex;align-items:center;gap:6px;}
  .pill{background:var(--card);border:1px solid var(--border);color:var(--text);border-radius:999px;padding:5px 10px;font-size:12px;cursor:pointer;}
  .pill.active{border-color:var(--accent);color:var(--accent);}
  #chat{flex:1;overflow-y:auto;padding:12px 14px;display:flex;flex-direction:column;gap:10px;}
  .msg{max-width:86%;padding:10px 13px;border-radius:14px;font-size:15px;line-height:1.45;word-break:break-word;white-space:pre-wrap;}
  .msg.user{align-self:flex-end;background:#261a12;border:1px solid #4d2e1b;color:#ffe6d5;}
  .msg.assistant{align-self:flex-start;background:var(--card);border:1px solid var(--border);}
  .msg .ts{display:block;margin-top:4px;font-size:10px;color:var(--muted);}
  .chips{display:flex;gap:8px;overflow-x:auto;padding:8px 14px 4px;flex-shrink:0;scrollbar-width:none;}
  .chips::-webkit-scrollbar{display:none;}
  .chip{flex-shrink:0;background:var(--card);border:1px solid var(--border);color:#cfd6e3;border-radius:999px;padding:6px 12px;font-size:12px;cursor:pointer;}
  .bar{padding:8px 12px calc(10px + env(safe-area-inset-bottom));border-top:1px solid var(--border);display:flex;gap:8px;align-items:center;background:#000;flex-shrink:0;}
  #inp{flex:1;background:var(--card);border:1px solid var(--border);border-radius:20px;color:var(--text);padding:10px 14px;font-size:15px;outline:none;}
  #inp:focus{border-color:var(--accent);}
  .btn{border:none;border-radius:50%;width:40px;height:40px;display:flex;align-items:center;justify-content:center;font-size:16px;cursor:pointer;flex-shrink:0;}
  #mic{background:var(--card);border:1px solid var(--border);color:var(--text);}
  #mic.rec{border-color:#ef4444;color:#ef4444;animation:pulse 1s infinite;}
  #send{background:var(--accent);color:#000;font-weight:700;}
  #send:disabled{opacity:.45;}
  @keyframes pulse{0%,100%{transform:scale(1)}50%{transform:scale(1.08)}}
</style>
</head>
<body>
<header>
  <div style="min-width:0">
    <div class="brand"><span id="macDot" class="dot"></span><span>小橘子随身中枢</span></div>
    <div id="hwMeta" class="meta">正在连接 XiaoJu Desk…</div>
  </div>
  <div class="tools">
    <button id="ttsBtn" class="pill active" onclick="toggleTts()">播报:开</button>
    <a class="pill" href="/" style="text-decoration:none">桌宠</a>
  </div>
</header>
<div id="chat"></div>
<div class="chips">
  <button class="chip" onclick="quickSend('查一下电脑现在状态')">系统状态</button>
  <button class="chip" onclick="quickSend('今天天气怎么样？')">查天气</button>
  <button class="chip" onclick="quickSend('提醒我 25 分钟后休息')">番茄钟</button>
  <button class="chip" onclick="prefill('帮我记一件事：')">记备忘</button>
</div>
<div class="bar">
  <button id="mic" class="btn" onclick="toggleMic()" title="语音输入">🎤</button>
  <input id="inp" type="text" placeholder="给桌面小橘子发指令…" onkeydown="if(event.key==='Enter')sendMsg()">
  <button id="send" class="btn" onclick="sendMsg()">↑</button>
</div>
<script>
const chatEl=document.getElementById('chat'),inpEl=document.getElementById('inp'),sendBtn=document.getElementById('send');
const macDot=document.getElementById('macDot'),hwMeta=document.getElementById('hwMeta'),ttsBtn=document.getElementById('ttsBtn'),micBtn=document.getElementById('mic');
let wantTts=true,localMsgs=[],recog=null,recActive=false,lastHistSig='';

function toggleTts(){
  wantTts=!wantTts;
  ttsBtn.textContent=wantTts?'播报:开':'播报:关';
  ttsBtn.classList.toggle('active',wantTts);
}
function prefill(t){inpEl.value=t;inpEl.focus();}
function quickSend(t){inpEl.value=t;sendMsg();}
function fmtTime(ts){
  if(!ts)return '';
  const d=new Date(ts*1000);
  return String(d.getHours()).padStart(2,'0')+':'+String(d.getMinutes()).padStart(2,'0');
}
function renderMsgs(list){
  chatEl.innerHTML='';
  if(!list.length){
    const e=document.createElement('div');
    e.className='msg assistant';
    e.textContent='喵～我是小橘子！你可以通过这里远程查看主机状态，或接入自定义语音/Agent 后端发送指令。';
    chatEl.appendChild(e);
    return;
  }
  for(const m of list){
    const d=document.createElement('div');
    d.className='msg '+(m.role==='user'?'user':'assistant');
    d.textContent=m.text||'';
    if(m.ts){const s=document.createElement('span');s.className='ts';s.textContent=fmtTime(m.ts);d.appendChild(s);}
    chatEl.appendChild(d);
  }
  chatEl.scrollTop=chatEl.scrollHeight;
}
function playAudioB64(b64){
  if(!b64||!wantTts)return;
  try{new Audio('data:audio/mpeg;base64,'+b64).play().catch(()=>{});}catch(e){}
}
async function refreshState(){
  try{
    const [hr,sr]=await Promise.all([
      fetch('/api/mobile/history',{cache:'no-store'}).then(r=>r.json()),
      fetch('/api/status',{cache:'no-store'}).then(r=>r.json()).catch(()=>null)
    ]);
    macDot.classList.toggle('on',!!hr.mac_online);
    if(sr&&sr.hw_pve){
      const p=sr.pve||{},n=sr.hw_nas||{},a=sr.hw_ai||{};
      hwMeta.textContent=(hr.mac_online?'助手在线':'仅面板在线')+' · CPU '+(sr.local?sr.local.cpu:0)+'% · 内存 '+(sr.local?sr.local.mem_pct:0)+'%';
    }else{
      hwMeta.textContent=hr.mac_online?'小橘子助手在线':'桌宠面板运行中（未挂载语音后端）';
    }
    const hist=hr.history||[];
    const sig=JSON.stringify(hist.map(x=>[x.role,x.text,x.ts]));
    if(sig!==lastHistSig){
      lastHistSig=sig;
      localMsgs=hist;
      renderMsgs(localMsgs);
    }
  }catch(e){}
}
async function sendMsg(){
  const text=inpEl.value.trim();
  if(!text)return;
  inpEl.value='';
  sendBtn.disabled=true;
  localMsgs.push({role:'user',text,ts:Date.now()/1000});
  localMsgs.push({role:'assistant',text:'小橘子思考中…',ts:Date.now()/1000,_pending:true});
  renderMsgs(localMsgs);
  try{
    const r=await fetch('/api/mobile/send',{
      method:'POST',
      headers:{'Content-Type':'application/json'},
      body:JSON.stringify({text,want_tts:wantTts})
    }).then(x=>x.json());
    const id=r.id;
    let done=false;
    for(let i=0;i<50;i++){
      await new Promise(res=>setTimeout(res,800));
      const p=await fetch('/api/mobile/poll?id='+encodeURIComponent(id),{cache:'no-store'}).then(x=>x.json());
      if(p.status==='done'){
        localMsgs=localMsgs.filter(m=>!m._pending);
        localMsgs.push({role:'assistant',text:p.reply||'好嘞。',ts:Date.now()/1000});
        renderMsgs(localMsgs);
        playAudioB64(p.audio_b64);
        done=true;
        break;
      }
    }
    if(!done){
      localMsgs=localMsgs.filter(m=>!m._pending);
      localMsgs.push({role:'assistant',text:'等待超时了，当前未挂载语音 Agent 后端或助手繁忙。',ts:Date.now()/1000});
      renderMsgs(localMsgs);
    }
  }catch(e){
    localMsgs=localMsgs.filter(m=>!m._pending);
    localMsgs.push({role:'assistant',text:'发送失败：'+e,ts:Date.now()/1000});
    renderMsgs(localMsgs);
  }finally{
    sendBtn.disabled=false;
    refreshState();
  }
}
function toggleMic(){
  const SR=window.SpeechRecognition||window.webkitSpeechRecognition;
  if(!SR){alert('当前浏览器不支持原生语音识别，请直接打字或用键盘语音输入法。');return;}
  if(recActive&&recog){recog.stop();return;}
  recog=new SR();
  recog.lang='zh-CN';
  recog.interimResults=false;
  recog.maxAlternatives=1;
  recog.onstart=()=>{recActive=true;micBtn.classList.add('rec');};
  recog.onend=()=>{recActive=false;micBtn.classList.remove('rec');};
  recog.onerror=()=>{recActive=false;micBtn.classList.remove('rec');};
  recog.onresult=(e)=>{
    const t=e.results&&e.results[0]&&e.results[0][0]&&e.results[0][0].transcript;
    if(t){inpEl.value=t;sendMsg();}
  };
  recog.start();
}
refreshState();
setInterval(refreshState,4000);
</script>
</body>
</html>
"""


class H(BaseHTTPRequestHandler):
    VOICE_STATE = {"phase": "idle", "text": "", "utterance_id": 0, "ts": 0}
    VOICE_AUDIO = b""
    MUSIC_STATE = {"state": "stopped", "title": "", "artist": "", "album": "", "duration": 0, "elapsed": 0, "index": 0, "queue_len": 0, "lyrics": [], "has_cover": False, "cover_id": 0, "ts": 0}
    MUSIC_COVER = b""
    MUSIC_CMD_QUEUE = deque(maxlen=10)
    MOBILE_QUEUE = deque()
    MOBILE_RESULTS = {}
    MOBILE_HISTORY = deque(maxlen=40)
    MOBILE_MAC_SEEN = 0.0

    def log_message(self, *a):
        pass

    def do_POST(self):
        if self.path.startswith("/api/presence"):
            try:
                ln = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(ln).decode("utf-8", errors="ignore"))
                with lock:
                    state["presence"] = body
            except Exception:
                pass
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")
        elif self.path.startswith("/api/voice_state"):
            try:
                ln = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(ln).decode("utf-8", errors="ignore"))
                with lock:
                    H.VOICE_STATE.update(body)
            except Exception:
                pass
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")
        elif self.path.startswith("/api/voice_audio"):
            try:
                ln = int(self.headers.get("Content-Length", "0"))
                data = self.rfile.read(ln)
                with lock:
                    H.VOICE_AUDIO = data
            except Exception:
                pass
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")
        elif self.path.startswith("/api/music_state"):
            try:
                ln = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(ln).decode("utf-8", errors="ignore"))
                with lock:
                    H.MUSIC_STATE.update(body)
            except Exception:
                pass
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")
        elif self.path.startswith("/api/music_cover"):
            try:
                ln = int(self.headers.get("Content-Length", "0"))
                data = self.rfile.read(ln)
                with lock:
                    H.MUSIC_COVER = data
            except Exception:
                pass
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")
        elif self.path.startswith("/api/music_cmd"):
            try:
                ln = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(ln).decode("utf-8", errors="ignore"))
                act = str(body.get("action", "")).strip().lower()
                if act in ("pause", "resume", "next", "prev", "stop"):
                    with lock:
                        H.MUSIC_CMD_QUEUE.append({"action": act, "ts": round(time.time(), 2)})
            except Exception:
                pass
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")
        elif self.path.startswith("/api/mobile/send"):
            resp_obj = {"ok": False}
            try:
                ln = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(ln).decode("utf-8", errors="ignore"))
                txt = str(body.get("text", "")).strip()
                want_tts = bool(body.get("want_tts", True))
                if txt:
                    tid = uuid.uuid4().hex[:12]
                    now_ts = round(time.time(), 2)
                    item = {"id": tid, "text": txt, "want_tts": want_tts, "ts": now_ts}
                    with lock:
                        H.MOBILE_QUEUE.append(item)
                        H.MOBILE_RESULTS[tid] = {"status": "pending", "text": txt, "ts": now_ts}
                        H.MOBILE_HISTORY.append({"role": "user", "text": txt, "ts": now_ts})
                    resp_obj = {"ok": True, "id": tid}
            except Exception as e:
                resp_obj = {"ok": False, "error": str(e)}
            b = json.dumps(resp_obj, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)
        elif self.path.startswith("/api/mobile/reply"):
            try:
                ln = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(ln).decode("utf-8", errors="ignore"))
                tid = str(body.get("id", "")).strip()
                reply = str(body.get("reply", "")).strip()
                audio_b64 = str(body.get("audio_b64", ""))
                now_ts = round(time.time(), 2)
                if tid:
                    with lock:
                        H.MOBILE_RESULTS[tid] = {
                            "status": "done",
                            "reply": reply,
                            "audio_b64": audio_b64,
                            "ts": now_ts,
                        }
                        H.MOBILE_HISTORY.append({"role": "assistant", "text": reply, "ts": now_ts})
                        if len(H.MOBILE_RESULTS) > 30:
                            old_keys = sorted(H.MOBILE_RESULTS.keys(), key=lambda k: H.MOBILE_RESULTS[k].get("ts", 0))[:-30]
                            for k in old_keys:
                                H.MOBILE_RESULTS.pop(k, None)
            except Exception:
                pass
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")
        else:
            self.send_response(404)
            self.end_headers()

    def do_GET(self):
        if self.path == "/manifest.json":
            b = MANIFEST_JSON
            ct = "application/manifest+json; charset=utf-8"
        elif self.path == "/sw.js":
            b = SW_JS
            ct = "application/javascript; charset=utf-8"
        elif self.path == "/icon-192.png":
            b = ICON_192
            ct = "image/png"
        elif self.path == "/icon-512.png":
            b = ICON_512
            ct = "image/png"
        elif self.path.startswith("/api/voice_state"):
            with lock:
                b = json.dumps(H.VOICE_STATE, ensure_ascii=False).encode()
            ct = "application/json; charset=utf-8"
        elif self.path.startswith("/api/voice_audio"):
            with lock:
                b = H.VOICE_AUDIO
            ct = "audio/mpeg"
        elif self.path.startswith("/api/music_state"):
            with lock:
                b = json.dumps(H.MUSIC_STATE, ensure_ascii=False).encode()
            ct = "application/json; charset=utf-8"
        elif self.path.startswith("/api/music_cover"):
            with lock:
                b = H.MUSIC_COVER
            ct = "image/jpeg"
        elif self.path.startswith("/api/music_cmd/next"):
            with lock:
                nxt = H.MUSIC_CMD_QUEUE.popleft() if H.MUSIC_CMD_QUEUE else None
            b = json.dumps(nxt, ensure_ascii=False).encode("utf-8")
            ct = "application/json; charset=utf-8"
        elif self.path.startswith("/api/presence"):
            with lock:
                b = json.dumps(state.get("presence", {}), ensure_ascii=False).encode()
            ct = "application/json; charset=utf-8"
        elif self.path.startswith("/api/status"):
            with lock:
                obj = dict(state)
                obj["app_ver"] = APP_VER
                b = json.dumps(obj, ensure_ascii=False).encode()
            ct = "application/json; charset=utf-8"
        elif self.path == "/mobile" or self.path.startswith("/mobile?"):
            b = MOBILE_HTML.encode("utf-8")
            ct = "text/html; charset=utf-8"
        elif self.path.startswith("/api/mobile/next"):
            with lock:
                H.MOBILE_MAC_SEEN = time.time()
                nxt = H.MOBILE_QUEUE.popleft() if H.MOBILE_QUEUE else None
            b = json.dumps(nxt, ensure_ascii=False).encode("utf-8")
            ct = "application/json; charset=utf-8"
        elif self.path.startswith("/api/mobile/poll"):
            qs = parse_qs(urlparse(self.path).query)
            tid = (qs.get("id") or [""])[0]
            with lock:
                res = H.MOBILE_RESULTS.get(tid, {"status": "pending"})
            b = json.dumps(res, ensure_ascii=False).encode("utf-8")
            ct = "application/json; charset=utf-8"
        elif self.path.startswith("/api/mobile/history"):
            with lock:
                obj = {
                    "mac_online": (time.time() - H.MOBILE_MAC_SEEN) < 12.0,
                    "history": list(H.MOBILE_HISTORY)[-30:],
                }
            b = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            ct = "application/json; charset=utf-8"
        else:
            b = HTML.encode()
            ct = "text/html; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", ct)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)


if __name__ == "__main__":
    threading.Thread(target=poll_loop, daemon=True).start()
    lan_ip = get_lan_ip()
    scheme = "http"
    print("=" * 58, flush=True)
    print(f"  XiaoJu Desk OLED StandBy running on port {PORT}", flush=True)
    print(f"  Local URL : {scheme}://127.0.0.1:{PORT}", flush=True)
    print(f"  Phone URL : {scheme}://{lan_ip}:{PORT}", flush=True)
    print("  Demo URLs : ?weather=rain | ?demo=music | ?demo=hydrate", flush=True)
    print(f"  Mobile UI : {scheme}://{lan_ip}:{PORT}/mobile", flush=True)
    print("=" * 58, flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()
