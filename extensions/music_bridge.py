#!/usr/bin/env python3
"""
XiaoJu Desk — Desktop Music Bridge (NetEase Cloud Music / QQ Music / Apple Music / Spotify)

Reads the active desktop media session (macOS media-control + NetEase 3.x local state fallback,
Windows SMTC, Linux playerctl, or YesPlayMusic local API) and syncs playback state, album artwork,
synced LRC lyrics, and touch controls (play/pause/next/prev) with XiaoJu Desk's pure-black OLED Music Stage.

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
NETEASE_LYRIC_API = f"{SCHEME_HTTPS}://music.163.com/api/song/lyric"
NETEASE_DETAIL_API = f"{SCHEME_HTTPS}://music.163.com/api/song/detail/"


def http_post(url: str, data: bytes, content_type: str = "application/json", timeout: float = 2.0) -> bool:
    req = urllib.request.Request(url, data=data, method="POST", headers={"Content-Type": content_type})
    try:
        with urllib.request.urlopen(req, timeout=timeout):
            return True
    except Exception:
        return False


def http_get_json(url: str, timeout: float = 2.5):
    req = urllib.request.Request(url, headers={"User-Agent": "XiaoJuDesk-MusicBridge/1.1"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8", errors="ignore").strip()
            return json.loads(raw) if raw else None
    except Exception:
        return None


def http_get_bytes(url: str, timeout: float = 4.0) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "XiaoJuDesk-MusicBridge/1.1"})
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


def fetch_netease_lyrics(song_id: str):
    """Fetch synced LRC lyrics directly by NetEase song ID (keyless, no login)."""
    if not song_id or not str(song_id).isdigit():
        return []
    url = f"{NETEASE_LYRIC_API}?id={song_id}&lv=1&tv=-1"
    data = http_get_json(url, timeout=3.5)
    if isinstance(data, dict):
        lrc = (data.get("lrc") or {}).get("lyric") or ""
        if lrc:
            return parse_lrc(lrc)
    return []


def fetch_synced_lyrics(title: str, artist: str, album: str = "", duration: float = 0.0, netease_id: str = ""):
    """Fetch synced LRC lyrics (NetEase song ID first if known, then free lrclib.net)."""
    if netease_id:
        ne_lrc = fetch_netease_lyrics(netease_id)
        if ne_lrc:
            return ne_lrc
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
            "netease_id": str(track.get("id") or ""),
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
# Helper: macOS NetEase Cloud Music 3.x Local State Reader
# (Fallback when NetEase 3.1.x does not publish to macOS Now Playing / MediaRemote)
# ---------------------------------------------------------------------------
class MacOSNetEaseLocalReader:
    def __init__(self):
        self.root = self._find_root()
        self._pl_mtime = 0.0
        self._pl_tracks = {}
        self._pl_order = []
        self._meta_cache = {}
        self._cover_cache = {}
        self._last_song_id = ""
        self._anchor_elapsed = 0.0
        self._anchor_wall = 0.0
        self._last_mmkv_raw = b""
        self._last_mmkv_change = 0.0
        self._last_cache_mtime = 0.0

    @staticmethod
    def _find_root():
        home = os.path.expanduser("~")
        candidates = [
            os.path.join(home, "Library", "Application Support", "com.netease.163music"),
            os.path.join(home, "Library", "Containers", "com.netease.163music", "Data"),
        ]
        for c in candidates:
            if os.path.isdir(os.path.join(c, "Documents", "storage")):
                return c
        return None

    def available(self) -> bool:
        if not self.root:
            self.root = self._find_root()
        return bool(self.root)

    @staticmethod
    def _is_running() -> bool:
        try:
            r = subprocess.run(["pgrep", "-ix", "NeteaseMusic"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=1.0)
            return r.returncode == 0
        except Exception:
            return False

    def _load_playing_list(self):
        if not self.root:
            return
        pl_path = os.path.join(self.root, "Documents", "storage", "file_storage", "webdata", "file", "playingList")
        if not os.path.isfile(pl_path):
            return
        try:
            mt = os.path.getmtime(pl_path)
            if mt == self._pl_mtime and self._pl_tracks:
                return
            with open(pl_path, "r", encoding="utf-8", errors="ignore") as f:
                data = json.load(f)
            self._pl_mtime = mt
            tracks = {}
            order = []
            items = data.get("list") if isinstance(data, dict) else (data if isinstance(data, list) else [])
            for item in items:
                if not isinstance(item, dict):
                    continue
                t = item.get("track") if isinstance(item.get("track"), dict) else item
                sid = str(t.get("id") or item.get("id") or "")
                if not sid:
                    continue
                artists_raw = t.get("artists") or t.get("ar") or []
                artist = ", ".join(str(a.get("name") or "") for a in artists_raw if isinstance(a, dict) and a.get("name"))
                alb_obj = t.get("album") or t.get("al") or {}
                album = str(alb_obj.get("name") or "") if isinstance(alb_obj, dict) else ""
                pic_url = str(alb_obj.get("picUrl") or "") if isinstance(alb_obj, dict) else ""
                dur_ms = float(t.get("duration") or t.get("dt") or 0)
                tracks[sid] = {
                    "id": sid,
                    "title": str(t.get("name") or ""),
                    "artist": artist,
                    "album": album,
                    "duration": round(dur_ms / 1000.0, 1) if dur_ms > 1000 else round(dur_ms, 1),
                    "pic_url": pic_url,
                }
                order.append(sid)
            self._pl_tracks = tracks
            self._pl_order = order
        except Exception:
            pass

    def _read_mmkv_last_playing(self):
        """Extract latest (song_id, elapsed_sec, mtime) from NetEase mmkv.default."""
        if not self.root:
            return None, None, 0.0
        mmkv_path = os.path.join(self.root, "Documents", "storage", "mmkv.default")
        if not os.path.isfile(mmkv_path):
            return None, None, 0.0
        try:
            mt = os.path.getmtime(mmkv_path)
            with open(mmkv_path, "rb") as f:
                blob = f.read()
        except Exception:
            return None, None, 0.0

        # MMKV is append-only; scan all occurrences of lastPlaying and keep the last valid JSON match
        matches = list(re.finditer(rb"lastPlaying", blob))
        if not matches:
            return None, None, mt

        best_sid = None
        best_sec = None
        best_raw = b""
        for m in reversed(matches):
            window = blob[m.end():m.end() + 600]
            # Look for JSON object inside window
            brace = window.find(b"{")
            if brace != -1:
                sub = window[brace:]
                # Find balanced closing brace
                depth = 0
                end_idx = -1
                for idx, ch in enumerate(sub):
                    if ch == 123:  # '{'
                        depth += 1
                    elif ch == 125:  # '}'
                        depth -= 1
                        if depth == 0:
                            end_idx = idx + 1
                            break
                if end_idx > 0:
                    raw_json = sub[:end_idx]
                    try:
                        obj = json.loads(raw_json.decode("utf-8", errors="ignore"))
                        if isinstance(obj, dict):
                            sid = (
                                obj.get("id")
                                or obj.get("trackId")
                                or obj.get("songId")
                                or (obj.get("track") or {}).get("id")
                            )
                            sec = None
                            for k in ("time", "currentTime", "progress", "playedTime", "position"):
                                if obj.get(k) is not None:
                                    val = float(obj[k])
                                    sec = val / 1000.0 if val > 7200 else val
                                    break
                            if sid:
                                best_sid = str(sid)
                                best_sec = sec
                                best_raw = raw_json
                                break
                    except Exception:
                        pass
            # Fallback regex on raw bytes around lastPlaying
            txt = window[:260].decode("utf-8", errors="ignore")
            m_id = re.search(r'"(?:id|trackId|songId)"\s*:\s*"?(\d{4,15})"?', txt)
            if m_id:
                best_sid = m_id.group(1)
                m_t = re.search(r'"(?:time|currentTime|progress|playedTime|position)"\s*:\s*([0-9]+(?:\.[0-9]+)?)', txt)
                if m_t:
                    val = float(m_t.group(1))
                    best_sec = val / 1000.0 if val > 7200 else val
                best_raw = window[:260]
                break

        if best_raw and best_raw != self._last_mmkv_raw:
            self._last_mmkv_raw = best_raw
            self._last_mmkv_change = time.time()
        return best_sid, best_sec, mt

    def _read_latest_cache_song(self):
        """Fallback: newest song ID in Caches/online_play_cache/<id>-_-_*.uc!"""
        if not self.root:
            return None, 0.0
        cdir = os.path.join(self.root, "Caches", "online_play_cache")
        if not os.path.isdir(cdir):
            return None, 0.0
        newest_id = None
        newest_mt = 0.0
        try:
            for name in os.listdir(cdir):
                m = re.match(r"^(\d{4,15})-_-_", name)
                if not m:
                    continue
                fp = os.path.join(cdir, name)
                mt = os.path.getmtime(fp)
                if mt > newest_mt:
                    newest_mt = mt
                    newest_id = m.group(1)
        except Exception:
            pass
        return newest_id, newest_mt

    def _fetch_track_detail_online(self, sid: str):
        if sid in self._meta_cache:
            return self._meta_cache[sid]
        url = f"{NETEASE_DETAIL_API}?id={sid}&ids=%5B{sid}%5D"
        j = http_get_json(url, timeout=3.0)
        if isinstance(j, dict) and j.get("songs"):
            s = j["songs"][0]
            artists = ", ".join(str(a.get("name") or "") for a in (s.get("artists") or []) if isinstance(a, dict))
            alb = s.get("album") or {}
            dur_ms = float(s.get("duration") or 0)
            meta = {
                "id": sid,
                "title": str(s.get("name") or ""),
                "artist": artists,
                "album": str(alb.get("name") or ""),
                "duration": round(dur_ms / 1000.0, 1) if dur_ms > 1000 else round(dur_ms, 1),
                "pic_url": str(alb.get("picUrl") or ""),
            }
            self._meta_cache[sid] = meta
            return meta
        return None

    def read(self):
        if not self.available() or not self._is_running():
            return {"state": "stopped"}

        self._load_playing_list()
        mmkv_sid, mmkv_sec, mmkv_mt = self._read_mmkv_last_playing()
        cache_sid, cache_mt = self._read_latest_cache_song()

        # Prefer the freshest signal between mmkv lastPlaying and online_play_cache
        sid = mmkv_sid
        if cache_sid and (not sid or cache_mt > mmkv_mt + 2.0):
            sid = cache_sid
            if cache_sid != self._last_song_id:
                mmkv_sec = 0.0
        if not sid and self._pl_order:
            sid = self._pl_order[0]
        if not sid:
            return {"state": "stopped"}

        meta = self._pl_tracks.get(sid) or self._fetch_track_detail_online(sid)
        if not meta or not meta.get("title"):
            return {"state": "stopped"}

        now = time.time()
        dur = float(meta.get("duration") or 0.0)

        if sid != self._last_song_id:
            self._last_song_id = sid
            self._anchor_elapsed = float(mmkv_sec or 0.0)
            self._anchor_wall = now
            self._last_cache_mtime = cache_mt
        elif mmkv_sec is not None and abs(mmkv_sec - (self._anchor_elapsed + (now - self._anchor_wall))) > 2.5:
            # Re-sync on manual seek or fresh mmkv write
            self._anchor_elapsed = float(mmkv_sec)
            self._anchor_wall = now

        elapsed = self._anchor_elapsed + (now - self._anchor_wall)
        if dur > 0:
            elapsed = min(elapsed, dur)
        elapsed = round(max(0.0, elapsed), 1)

        # Fetch cover once per pic_url
        pic_url = meta.get("pic_url") or ""
        cover_bytes = b""
        if pic_url:
            if pic_url not in self._cover_cache:
                sep = "&" if "?" in pic_url else "?"
                self._cover_cache[pic_url] = http_get_bytes(f"{pic_url}{sep}param=480y480", timeout=4.0)
            cover_bytes = self._cover_cache.get(pic_url) or b""

        return {
            "state": "playing",
            "title": meta["title"],
            "artist": meta["artist"],
            "album": meta["album"],
            "duration": dur,
            "elapsed": elapsed,
            "cover_bytes": cover_bytes,
            "cover_key": pic_url or f"netease:{sid}",
            "netease_id": sid,
        }

    @staticmethod
    def control(action: str):
        # NetEase macOS global shortcuts (when enabled in NetEase Settings -> Shortcuts)
        key_scripts = {
            "pause": 'tell application "System Events" to keystroke "p" using {command down, option down}',
            "resume": 'tell application "System Events" to keystroke "p" using {command down, option down}',
            "stop": 'tell application "System Events" to keystroke "p" using {command down, option down}',
            "next": 'tell application "System Events" to key code 124 using {command down, option down}',
            "prev": 'tell application "System Events" to key code 123 using {command down, option down}',
        }
        script = key_scripts.get(action)
        if script:
            try:
                subprocess.run(["osascript", "-e", script], timeout=2.0, check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except Exception:
                pass


# ---------------------------------------------------------------------------
# Backend 1: macOS (media-control + NetEase 3.x local state fallback)
# ---------------------------------------------------------------------------
class MacOSBackend:
    name = "macOS media-control + NetEase 3.x local"

    def __init__(self):
        self.bin = shutil.which("media-control") or self._find_brew_bin("media-control")
        self.netease_local = MacOSNetEaseLocalReader()
        self._last_source = "media-control"

    @staticmethod
    def _find_brew_bin(name: str):
        for p in (f"/opt/homebrew/bin/{name}", f"/usr/local/bin/{name}"):
            if os.path.isfile(p) and os.access(p, os.X_OK):
                return p
        return None

    def available(self) -> bool:
        return bool(self.bin) or self.netease_local.available()

    def _read_media_control(self):
        if not self.bin:
            return None
        try:
            out = subprocess.check_output([self.bin, "get"], text=True, timeout=2.5).strip()
            if not out or out == "null":
                return None
            j = json.loads(out)
        except Exception:
            return None
        if not isinstance(j, dict) or not j.get("title"):
            return None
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
            "netease_id": "",
        }

    def read(self):
        mc = self._read_media_control()
        if mc and mc.get("state") in ("playing", "paused"):
            self._last_source = "media-control"
            return mc
        if self.netease_local.available():
            ne = self.netease_local.read()
            if ne and ne.get("state") in ("playing", "paused"):
                self._last_source = "netease-local"
                return ne
        return {"state": "stopped"}

    def control(self, action: str):
        if self._last_source == "netease-local":
            self.netease_local.control(action)
            return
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
            "netease_id": "",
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
                "netease_id": "",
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
        print("[setup] macOS 需要先安装 media-control（或打开网易云音乐 3.x）：")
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
    parser.add_argument("--no-lyrics", action="store_true", help="Disable automatic synced lyrics lookup")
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
        netease_id = info.get("netease_id", "")
        track_key = f"{netease_id}|{title}|{artist}"

        if track_key != last_track_key:
            last_track_key = track_key
            print(f"[music_bridge] Now playing: {title} - {artist}", flush=True)
            if not args.no_lyrics:
                cached_lyrics = fetch_synced_lyrics(title, artist, album, dur, netease_id=netease_id)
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
