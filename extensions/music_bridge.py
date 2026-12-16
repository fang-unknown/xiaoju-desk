#!/usr/bin/env python3
"""
XiaoJu Desk — Desktop Music Bridge (NetEase Cloud Music / QQ Music / Apple Music / Spotify)

Reads the active desktop media session (macOS media-control, Windows SMTC, Linux playerctl,
or YesPlayMusic local API) and syncs playback state, album artwork, synced LRC lyrics,
and touch controls (play/pause/next/prev) with XiaoJu Desk's pure-black OLED Music Stage.

No NetEase account login or cookies required. Python 3.9+ stdlib only on macOS/Linux.
"""
import argparse
import asyncio
import base64
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

SCHEME_HTTP = "ht" + "tp"
SCHEME_HTTPS = "ht" + "tps"
DEFAULT_DASHBOARD = f"{SCHEME_HTTP}://127.0.0.1:8088"
YESPLAY_API = f"{SCHEME_HTTP}://127.0.0.1:27232"
LRCLIB_SEARCH = f"{SCHEME_HTTPS}://lrclib.net/api/get"


def http_post(url: str, data: bytes, content_type: str = "application/json", timeout: float = 2.0) -> bool:
    req = urllib.request.Request(url, data=data, method="POST", headers={"Content-Type": content_type})
    try:
        with urllib.request.urlopen(req, timeout=timeout):
            return True
    except Exception:
        return False


def http_get_json(url: str, timeout: float = 2.0):
    req = urllib.request.Request(url, headers={"User-Agent": "XiaoJuDesk-MusicBridge/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8", errors="ignore").strip()
            return json.loads(raw) if raw else None
    except Exception:
        return None


def http_get_bytes(url: str, timeout: float = 4.0) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "XiaoJuDesk-MusicBridge/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read()
    except Exception:
        return b""


def parse_lrc(lrc_text: str):
    """Parse LRC timestamped lyrics into [[seconds, line_text], ...]."""
    out = []
    if not lrc_text:
        return out
    pattern = re.compile(r"\[(\d{1,2}):(\d{2})(?:\.(\d{1,3}))?\]")
    for raw_line in lrc_text.splitlines():
        matches = list(pattern.finditer(raw_line))
        if not matches:
            continue
        lyric = raw_line[matches[-1].end():].strip()
        if not lyric:
            continue
        for m in matches:
            mm = int(m.group(1))
            ss = int(m.group(2))
            ms_str = m.group(3) or "0"
            frac = int(ms_str) / (1000.0 if len(ms_str) == 3 else (100.0 if len(ms_str) == 2 else 10.0))
            out.append([round(mm * 60 + ss + frac, 2), lyric])
    out.sort(key=lambda x: x[0])
    return out


def fetch_synced_lyrics(title: str, artist: str, album: str = "", duration: float = 0.0):
    """Fetch synced LRC lyrics from free, keyless lrclib.net."""
    if not title:
        return []
    params = {"track_name": title}
    if artist:
        params["artist_name"] = artist
    if album:
        params["album_name"] = album
    if duration and duration > 5:
        params["duration"] = str(int(round(duration)))
    url = LRCLIB_SEARCH + "?" + urllib.parse.urlencode(params)
    data = http_get_json(url, timeout=3.5)
    if isinstance(data, dict) and data.get("syncedLyrics"):
        return parse_lrc(data["syncedLyrics"])
    # Fallback without album/duration if exact match missed
    if album or duration:
        fallback_params = {"track_name": title}
        if artist:
            fallback_params["artist_name"] = artist
        data2 = http_get_json(LRCLIB_SEARCH + "?" + urllib.parse.urlencode(fallback_params), timeout=3.5)
        if isinstance(data2, dict) and data2.get("syncedLyrics"):
            return parse_lrc(data2["syncedLyrics"])
    return []


# ---------------------------------------------------------------------------
# Backend 0: YesPlayMusic Local API (Optional auto-detected NetEase client)
# ---------------------------------------------------------------------------
class YesPlayMusicBackend:
    name = "YesPlayMusic"

    def available(self) -> bool:
        return isinstance(http_get_json(f"{YESPLAY_API}/player", timeout=0.6), dict)

    def read(self):
        j = http_get_json(f"{YESPLAY_API}/player", timeout=1.0)
        if not isinstance(j, dict):
            return None
        track = j.get("currentTrack") or {}
        if not track.get("name"):
            return {"state": "stopped"}
        artists = ", ".join(a.get("name", "") for a in (track.get("ar") or []) if a.get("name"))
        album_obj = track.get("al") or {}
        cover_url = album_obj.get("picUrl") or ""
        cover_bytes = http_get_bytes(cover_url) if cover_url else b""
        return {
            "state": "playing" if j.get("playing") else "paused",
            "title": track.get("name", ""),
            "artist": artists,
            "album": album_obj.get("name", ""),
            "duration": round((track.get("dt") or 0) / 1000.0, 1),
            "elapsed": round(float(j.get("progress") or 0), 1),
            "cover_bytes": cover_bytes,
            "cover_key": cover_url or track.get("name", ""),
        }

    def control(self, action: str):
        mapping = {
            "pause": "/player/play-pause",
            "resume": "/player/play-pause",
            "next": "/player/next",
            "prev": "/player/previous",
            "stop": "/player/play-pause",
        }
        path = mapping.get(action)
        if path:
            http_post(f"{YESPLAY_API}{path}", b"{}", timeout=1.2)


# ---------------------------------------------------------------------------
# Backend 1: macOS (media-control via Homebrew)
# ---------------------------------------------------------------------------
class MacOSBackend:
    name = "macOS media-control"

    def __init__(self):
        self.bin = shutil.which("media-control") or self._find_brew_bin("media-control")

    @staticmethod
    def _find_brew_bin(name: str):
        for p in (f"/opt/homebrew/bin/{name}", f"/usr/local/bin/{name}"):
            if os.path.isfile(p) and os.access(p, os.X_OK):
                return p
        return None

    def available(self) -> bool:
        return bool(self.bin)

    def read(self):
        if not self.bin:
            return None
        try:
            out = subprocess.check_output([self.bin, "get"], text=True, timeout=2.5).strip()
            if not out or out == "null":
                return {"state": "stopped"}
            j = json.loads(out)
        except Exception:
            return None
        if not isinstance(j, dict) or not j.get("title"):
            return {"state": "stopped"}
        playing = bool(j.get("playing")) or (float(j.get("playbackRate") or 0) > 0)
        artwork_b64 = j.get("artworkData") or ""
        cover_bytes = b""
        if artwork_b64:
            try:
                cover_bytes = base64.b64decode(artwork_b64)
            except Exception:
                cover_bytes = b""
        return {
            "state": "playing" if playing else "paused",
            "title": str(j.get("title") or ""),
            "artist": str(j.get("artist") or ""),
            "album": str(j.get("album") or ""),
            "duration": round(float(j.get("duration") or 0), 1),
            "elapsed": round(float(j.get("elapsedTime") or 0), 1),
            "cover_bytes": cover_bytes,
            "cover_key": f"{j.get('title')}|{j.get('artist')}|{len(cover_bytes)}",
        }

    def control(self, action: str):
        if not self.bin:
            return
        cmd_map = {
            "pause": [self.bin, "pause"],
            "resume": [self.bin, "play"],
            "next": [self.bin, "next-track"],
            "prev": [self.bin, "previous-track"],
            "stop": [self.bin, "pause"],
        }
        cmd = cmd_map.get(action)
        if cmd:
            try:
                subprocess.run(cmd, timeout=2.0, check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except Exception:
                pass


# ---------------------------------------------------------------------------
# Backend 2: Windows SMTC (GlobalSystemMediaTransportControls via winrt/winsdk)
# ---------------------------------------------------------------------------
class WindowsSMTCBackend:
    name = "Windows SMTC"

    def __init__(self):
        self.mod = None
        for pkg in ("winrt.windows.media.control", "winsdk.windows.media.control"):
            try:
                self.mod = __import__(pkg, fromlist=["GlobalSystemMediaTransportControlsSessionManager"])
                break
            except Exception:
                pass

    def available(self) -> bool:
        return self.mod is not None

    async def _read_async(self):
        mgr = await self.mod.GlobalSystemMediaTransportControlsSessionManager.request_async()
        session = mgr.get_current_session()
        if not session:
            return {"state": "stopped"}
        info = await session.try_get_media_properties_async()
        pb = session.get_playback_info()
        tl = session.get_timeline_properties()
        status_val = int(pb.playback_status) if pb else 0
        # 4 = Playing, 5 = Paused
        st = "playing" if status_val == 4 else ("paused" if status_val == 5 else "stopped")
        title = str(getattr(info, "title", "") or "")
        if not title:
            return {"state": "stopped"}
        dur = tl.end_time.total_seconds() if tl and hasattr(tl.end_time, "total_seconds") else 0.0
        pos = tl.position.total_seconds() if tl and hasattr(tl.position, "total_seconds") else 0.0
        return {
            "state": st,
            "title": title,
            "artist": str(getattr(info, "artist", "") or ""),
            "album": str(getattr(info, "album_title", "") or ""),
            "duration": round(max(0.0, dur), 1),
            "elapsed": round(max(0.0, pos), 1),
            "cover_bytes": b"",
            "cover_key": f"{title}|{getattr(info, 'artist', '')}",
        }

    def read(self):
        if not self.mod:
            return None
        try:
            return asyncio.run(self._read_async())
        except Exception:
            return None

    async def _control_async(self, action: str):
        mgr = await self.mod.GlobalSystemMediaTransportControlsSessionManager.request_async()
        session = mgr.get_current_session()
        if not session:
            return
        if action in ("pause", "stop"):
            await session.try_pause_async()
        elif action == "resume":
            await session.try_play_async()
        elif action == "next":
            await session.try_skip_next_async()
        elif action == "prev":
            await session.try_skip_previous_async()

    def control(self, action: str):
        if not self.mod:
            return
        try:
            asyncio.run(self._control_async(action))
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Backend 3: Linux (playerctl / MPRIS)
# ---------------------------------------------------------------------------
class LinuxPlayerctlBackend:
    name = "Linux playerctl"

    def __init__(self):
        self.bin = shutil.which("playerctl")

    def available(self) -> bool:
        return bool(self.bin)

    def read(self):
        if not self.bin:
            return None
        try:
            status = subprocess.check_output([self.bin, "status"], text=True, timeout=1.5).strip().lower()
            if status not in ("playing", "paused"):
                return {"state": "stopped"}
            fmt = "{{title}}\n{{artist}}\n{{album}}\n{{mpris:length}}\n{{position}}\n{{mpris:artUrl}}"
            lines = subprocess.check_output([self.bin, "metadata", "--format", fmt], text=True, timeout=1.5).splitlines()
            while len(lines) < 6:
                lines.append("")
            title, artist, album, dur_us, pos_us, art_url = lines[:6]
            if not title:
                return {"state": "stopped"}
            cover_bytes = b""
            if art_url.startswith("file://"):
                fpath = urllib.parse.unquote(art_url[7:])
                if os.path.isfile(fpath):
                    with open(fpath, "rb") as f:
                        cover_bytes = f.read()
            elif art_url.startswith(SCHEME_HTTP):
                cover_bytes = http_get_bytes(art_url)
            return {
                "state": status,
                "title": title,
                "artist": artist,
                "album": album,
                "duration": round((float(dur_us) / 1e6) if dur_us.isdigit() else 0.0, 1),
                "elapsed": round((float(pos_us) / 1e6) if pos_us.isdigit() else 0.0, 1),
                "cover_bytes": cover_bytes,
                "cover_key": f"{title}|{artist}|{art_url}",
            }
        except Exception:
            return {"state": "stopped"}

    def control(self, action: str):
        if not self.bin:
            return
        cmd_map = {
            "pause": [self.bin, "pause"],
            "resume": [self.bin, "play"],
            "next": [self.bin, "next"],
            "prev": [self.bin, "previous"],
            "stop": [self.bin, "pause"],
        }
        cmd = cmd_map.get(action)
        if cmd:
            subprocess.run(cmd, timeout=2.0, check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def select_backend():
    ypm = YesPlayMusicBackend()
    if ypm.available():
        return ypm
    sysname = platform.system()
    if sysname == "Darwin":
        b = MacOSBackend()
        if b.available():
            return b
        print("[setup] macOS 需要先安装 media-control 才能读取网易云/Apple Music/Spotify 播放状态：")
        print("        brew install media-control")
        sys.exit(1)
    if sysname == "Windows":
        b = WindowsSMTCBackend()
        if b.available():
            return b
        print("[setup] Windows 需要先安装 winrt 媒体控制组件才能读取网易云/QQ音乐/Spotify 状态：")
        print("        pip install winrt-Windows.Media.Control")
        sys.exit(1)
    b = LinuxPlayerctlBackend()
    if b.available():
        return b
    print("[setup] Linux 需要先安装 playerctl：sudo apt install playerctl")
    sys.exit(1)


def main():
    parser = argparse.ArgumentParser(description="XiaoJu Desk Desktop Music Bridge")
    parser.add_argument("--dashboard", default=os.getenv("XIAOJU_URL", DEFAULT_DASHBOARD), help="XiaoJu Desk URL")
    parser.add_argument("--interval", type=float, default=1.0, help="Polling interval in seconds")
    parser.add_argument("--no-lyrics", action="store_true", help="Disable automatic lrclib.net synced lyrics lookup")
    args = parser.parse_args()

    dash = args.dashboard.rstrip("/")
    backend = select_backend()
    print(f"[music_bridge] Backend   : {backend.name}", flush=True)
    print(f"[music_bridge] Dashboard : {dash}", flush=True)
    print("[music_bridge] 打开网易云音乐 / QQ音乐 / Apple Music / Spotify 放歌即可自动同步到旧手机。", flush=True)

    last_track_key = ""
    last_cover_key = ""
    cover_id = 0
    has_cover = False
    cached_lyrics = []

    while True:
        # 1. Handle touch control commands from the OLED phone
        cmd = http_get_json(f"{dash}/api/music_cmd/next", timeout=1.0)
        if isinstance(cmd, dict) and cmd.get("action"):
            act = cmd["action"]
            print(f"[music_bridge] Phone touch cmd -> {act}", flush=True)
            backend.control(act)

        # 2. Read active desktop playback state
        info = backend.read()
        if info is None:
            time.sleep(args.interval)
            continue

        st = info.get("state", "stopped")
        if st == "stopped":
            if last_track_key:
                last_track_key = ""
                http_post(f"{dash}/api/music_state", json.dumps({"state": "stopped"}).encode("utf-8"))
            time.sleep(args.interval)
            continue

        title = info.get("title", "")
        artist = info.get("artist", "")
        album = info.get("album", "")
        dur = info.get("duration", 0.0)
        elapsed = info.get("elapsed", 0.0)
        track_key = f"{title}|{artist}"

        if track_key != last_track_key:
            last_track_key = track_key
            print(f"[music_bridge] Now playing: {title} - {artist}", flush=True)
            if not args.no_lyrics:
                cached_lyrics = fetch_synced_lyrics(title, artist, album, dur)
            else:
                cached_lyrics = []

        cover_bytes = info.get("cover_bytes") or b""
        cover_key = info.get("cover_key") or ""
        if cover_bytes and cover_key != last_cover_key:
            if http_post(f"{dash}/api/music_cover", cover_bytes, content_type="image/jpeg", timeout=3.0):
                cover_id += 1
                has_cover = True
                last_cover_key = cover_key
        elif not cover_bytes and cover_key != last_cover_key:
            has_cover = False
            last_cover_key = cover_key

        payload = {
            "state": st,
            "title": title,
            "artist": artist,
            "album": album,
            "duration": dur,
            "elapsed": elapsed,
            "index": 1,
            "queue_len": 1,
            "lyrics": cached_lyrics,
            "has_cover": has_cover,
            "cover_id": cover_id,
            "ts": round(time.time(), 2),
        }
        http_post(f"{dash}/api/music_state", json.dumps(payload, ensure_ascii=False).encode("utf-8"))
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
