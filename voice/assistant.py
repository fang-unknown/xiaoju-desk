#!/usr/bin/env python3
"""
XiaoJu Desk — Hands-free Wake-Word Voice Companion (Open-Source Edition)
- Wake Word (KWS): sherpa-onnx WenetSpeech 3.3M ("小橘子", customizable in keywords_xiaoju.txt)
- Local ASR:       sherpa-onnx SenseVoice-Small int8 (~0.1s local transcription)
- Free TTS:        Microsoft Edge-TTS (no API key required)
- LLM Backend:     Any OpenAI-compatible Chat Completions API (DeepSeek / Doubao / Qwen / OpenAI / Gemini)
- Dual Audio Mode:
    * mic (default): Computer built-in / USB microphone via sounddevice (Mac / Windows / Linux)
    * udp (optional): 16kHz mono s16le PCM over UDP (e.g. Android phone mic via scrcpy + ffmpeg)
"""
from __future__ import annotations

import argparse
import asyncio
import collections
import json
import math
import os
import platform
import queue
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import wave
from pathlib import Path

import edge_tts
import sherpa_onnx

BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = Path(os.getenv("XIAOJU_CONFIG", str(BASE_DIR / "config.json")))
KWS_DIR = BASE_DIR / "models" / "sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01"
SV_DIR = BASE_DIR / "models" / "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17"
KEYWORDS_FILE = BASE_DIR / "voice" / "keywords_xiaoju.txt"

SAMPLE_RATE = 16000
CHUNK_SAMPLES = 1600  # 100ms per frame
WAKE_CHIME_PATH = Path(tempfile.gettempdir()) / "xiaoju_wake.wav"

announce_q: queue.Queue[str] = queue.Queue()


def load_voice_config() -> dict:
    defaults = {
        "input_mode": "mic",
        "udp_port": 18092,
        "dash_host": "127.0.0.1",
        "dash_port": 8088,
        "api_host": "api.deepseek.com",
        "api_path": "/v1/chat/completions",
        "api_key": "",
        "model": "deepseek-chat",
        "tts_voice": "zh-CN-XiaoxiaoNeural",
        "wake_sound": True,
    }
    if CONFIG_PATH.exists():
        try:
            raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("voice"), dict):
                defaults.update(raw["voice"])
        except Exception as e:
            print(f"[voice] Warning: failed to parse {CONFIG_PATH}: {e}", flush=True)
    if os.getenv("XIAOJU_API_KEY"):
        defaults["api_key"] = os.getenv("XIAOJU_API_KEY")
    if os.getenv("XIAOJU_API_HOST"):
        defaults["api_host"] = os.getenv("XIAOJU_API_HOST")
    if os.getenv("XIAOJU_MODEL"):
        defaults["model"] = os.getenv("XIAOJU_MODEL")
    return defaults


def dash_url(cfg: dict, path: str) -> str:
    scheme = "http"
    return f"{scheme}://{cfg['dash_host']}:{int(cfg['dash_port'])}{path}"


def post_json(cfg: dict, path: str, payload: dict) -> None:
    try:
        req = urllib.request.Request(
            dash_url(cfg, path),
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=2.5):
            pass
    except Exception:
        pass


def set_voice_state(cfg: dict, phase: str, text: str = "", utterance_id: int = 0) -> None:
    post_json(
        cfg,
        "/api/voice_state",
        {"phase": phase, "text": text, "utterance_id": utterance_id, "ts": round(time.time(), 2)},
    )


def pcm_rms_db(pcm_bytes: bytes) -> float:
    n = len(pcm_bytes) // 2
    if n == 0:
        return -90.0
    samples = struct.unpack(f"<{n}h", pcm_bytes[: n * 2])
    rms = math.sqrt(sum(s * s for s in samples) / n) / 32768.0
    return 20.0 * math.log10(max(rms, 1e-5))


def ensure_wake_chime(path: Path = WAKE_CHIME_PATH) -> Path:
    if path.exists() and path.stat().st_size >= 1000:
        return path
    sr = 44100
    total_dur = 0.165
    n_frames = int(sr * total_dur)
    pcm = bytearray(n_frames * 2)
    tau2 = 2.0 * math.pi
    for i in range(n_frames):
        t = i / sr
        val = 0.0
        if t < 0.075:
            fi1 = math.sin(min(t / 0.008, 1.0) * math.pi * 0.5)
            fo1 = max(0.0, (0.075 - t) / 0.006) if t > 0.069 else 1.0
            env1 = fi1 * fo1 * math.exp(-t / 0.032)
            val += 0.36 * env1 * (math.sin(tau2 * 587.33 * t) + 0.22 * math.sin(tau2 * 1174.66 * t))
        if t >= 0.055:
            t2 = t - 0.055
            fi2 = math.sin(min(t2 / 0.008, 1.0) * math.pi * 0.5)
            fo2 = max(0.0, (0.110 - t2) / 0.015) if t2 > 0.095 else 1.0
            env2 = fi2 * fo2 * math.exp(-t2 / 0.045)
            val += 0.40 * env2 * (math.sin(tau2 * 880.00 * t2) + 0.18 * math.sin(tau2 * 1760.00 * t2))
        struct.pack_into("<h", pcm, i * 2, max(-32767, min(32767, int(val * 32767.0))))
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(bytes(pcm))
    return path


def play_audio_file(path: Path, blocking: bool = True) -> None:
    sysname = platform.system()
    cmd = None
    if sysname == "Darwin" and shutil.which("afplay"):
        cmd = ["afplay", str(path)]
    elif shutil.which("ffplay"):
        cmd = ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet", str(path)]
    elif sysname == "Linux" and shutil.which("mpg123") and path.suffix.lower() == ".mp3":
        cmd = ["mpg123", "-q", str(path)]
    elif sysname == "Linux" and shutil.which("aplay") and path.suffix.lower() == ".wav":
        cmd = ["aplay", "-q", str(path)]
    elif sysname == "Windows":
        ps_cmd = (
            f"Add-Type -AssemblyName presentationCore; "
            f"$p = New-Object System.Windows.Media.MediaPlayer; "
            f"$p.Open([uri]'{path}'); $p.Play(); Start-Sleep -Seconds 6"
        )
        cmd = ["powershell", "-NoProfile", "-Command", ps_cmd]
    if not cmd:
        return
    if blocking:
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


async def synth_edge_tts(text: str, voice: str) -> bytes:
    comm = edge_tts.Communicate(text, voice)
    chunks = []
    async for chunk in comm.stream():
        if chunk["type"] == "audio":
            chunks.append(chunk["data"])
    return b"".join(chunks)


def speak_text(text: str, cfg: dict) -> None:
    uid = int(time.time() * 1000)
    set_voice_state(cfg, "speaking", text, uid)
    try:
        mp3 = asyncio.run(synth_edge_tts(text, cfg.get("tts_voice", "zh-CN-XiaoxiaoNeural")))
        if mp3:
            tmp_mp3 = Path(tempfile.gettempdir()) / "xiaoju_reply.mp3"
            tmp_mp3.write_bytes(mp3)
            play_audio_file(tmp_mp3, blocking=True)
            time.sleep(0.3)
            return
    except Exception as e:
        print(f"[voice] TTS error: {e}", flush=True)
    time.sleep(max(2.2, len(text) * 0.22))


def load_models():
    if not KWS_DIR.exists():
        sys.exit(f"[voice] Missing KWS model at {KWS_DIR}. Run `python3 voice/download_models.py` first.")
    kws = sherpa_onnx.KeywordSpotter(
        tokens=str(KWS_DIR / "tokens.txt"),
        encoder=str(KWS_DIR / "encoder-epoch-12-avg-2-chunk-16-left-64.int8.onnx"),
        decoder=str(KWS_DIR / "decoder-epoch-12-avg-2-chunk-16-left-64.int8.onnx"),
        joiner=str(KWS_DIR / "joiner-epoch-12-avg-2-chunk-16-left-64.int8.onnx"),
        keywords_file=str(KEYWORDS_FILE),
        num_threads=2,
        keywords_score=1.8,
        keywords_threshold=0.18,
    )
    asr = None
    sv_model = SV_DIR / "model.int8.onnx"
    sv_tokens = SV_DIR / "tokens.txt"
    if sv_model.exists() and sv_tokens.exists():
        print("[voice] Loading local SenseVoice-Small int8 ASR...", flush=True)
        asr = sherpa_onnx.OfflineRecognizer.from_sense_voice(
            model=str(sv_model),
            tokens=str(sv_tokens),
            num_threads=2,
            use_itn=True,
        )
    else:
        print("[voice] Warning: SenseVoice model not found. Run `python3 voice/download_models.py`.", flush=True)
    return kws, asr


def transcribe_pcm(asr, pcm_bytes: bytes) -> str:
    if asr is None or not pcm_bytes:
        return ""
    n = len(pcm_bytes) // 2
    samples = [s / 32768.0 for s in struct.unpack(f"<{n}h", pcm_bytes[: n * 2])]
    s = asr.create_stream()
    s.accept_waveform(SAMPLE_RATE, samples)
    asr.decode_stream(s)
    return (s.result.text or "").strip()


# ===== Built-in Open-Source Tools (Host Status & Spoken Timer) =====
def tool_get_system_status(cfg: dict) -> dict:
    try:
        with urllib.request.urlopen(dash_url(cfg, "/api/status"), timeout=3.0) as r:
            st = json.loads(r.read().decode("utf-8", errors="ignore"))
        return {
            "local": st.get("local", {}),
            "weather": st.get("weather", {}),
            "alerts": st.get("alerts", []),
        }
    except Exception as e:
        return {"error": str(e)}


def tool_set_timer(seconds: int, label: str = "提醒") -> dict:
    sec = max(5, min(7200, int(seconds)))

    def _ring() -> None:
        time.sleep(sec)
        announce_q.put(f"主人，{label}的时间到啦！")

    threading.Thread(target=_ring, daemon=True).start()
    return {"ok": True, "seconds": sec, "label": label}


TOOLS_SCHEMA = [
    {
        "type": "function",
        "function": {
            "name": "get_system_status",
            "description": "查询当前电脑的实时 CPU、内存、磁盘、运行时间以及当地天气状态。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_timer",
            "description": "设置一个后台语音倒计时提醒，到时间小橘子会自动开口提醒。",
            "parameters": {
                "type": "object",
                "properties": {
                    "seconds": {"type": "integer", "description": "倒计时秒数"},
                    "label": {"type": "string", "description": "提醒内容"},
                },
                "required": ["seconds", "label"],
            },
        },
    },
]


def chat_openai_compat(user_text: str, history: list[dict], cfg: dict) -> str:
    api_key = str(cfg.get("api_key", "")).strip()
    if not api_key:
        return "我还没配置大模型密钥呢，请在 config.json 的 voice.api_key 里填入你的 API Key。"

    scheme = "https"
    endpoint = f"{scheme}://{cfg['api_host']}{cfg['api_path']}"
    system_msg = {
        "role": "system",
        "content": (
            "你是住在主人桌面上的一只像素橘猫助手「小橘子」。"
            "请用简短、自然口语化的中文回复（1-3 句话，适合直接语音播报），不要输出星号、井号或列表符号。"
            "如果主人问电脑状态或天气，先调用 get_system_status；如果需要倒计时提醒，调用 set_timer。"
            "如果主人明确结束对话（如好了、谢谢、没事了、再见），请在回复末尾加上 [END]。"
        ),
    }
    messages = [system_msg] + history[-12:] + [{"role": "user", "content": user_text}]

    def _call(msgs: list[dict]) -> dict:
        body = {
            "model": cfg.get("model", "deepseek-chat"),
            "messages": msgs,
            "tools": TOOLS_SCHEMA,
            "temperature": 0.6,
            "max_tokens": 256,
        }
        req = urllib.request.Request(
            endpoint,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=20.0) as r:
            return json.loads(r.read().decode("utf-8", errors="ignore"))

    try:
        res = _call(messages)
        msg = res["choices"][0]["message"]
        if msg.get("tool_calls"):
            messages.append(msg)
            for tc in msg["tool_calls"]:
                fn = tc["function"]["name"]
                args = json.loads(tc["function"].get("arguments") or "{}")
                if fn == "get_system_status":
                    out = tool_get_system_status(cfg)
                elif fn == "set_timer":
                    out = tool_set_timer(args.get("seconds", 60), args.get("label", "提醒"))
                else:
                    out = {"error": f"unknown tool {fn}"}
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc["id"],
                        "content": json.dumps(out, ensure_ascii=False),
                    }
                )
            res = _call(messages)
            msg = res["choices"][0]["message"]
        reply = (msg.get("content") or "").strip() or "收到啦。"
        history.append({"role": "user", "content": user_text})
        history.append({"role": "assistant", "content": reply.replace("[END]", "").strip()})
        return reply
    except Exception as e:
        print(f"[voice] LLM error: {e}", flush=True)
        return "刚刚连大模型有点卡壳，你过两秒再喊我试试。"


# ===== Dual Audio Sources: Computer Mic (sounddevice) OR Android Phone Mic (UDP) =====
def start_audio_source(mode: str, udp_port: int, audio_q: queue.Queue[bytes]):
    if mode == "udp":
        def _udp_reader() -> None:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("127.0.0.1", udp_port))
            print(f"[voice] Audio input: UDP 127.0.0.1:{udp_port} (16kHz mono s16le PCM)", flush=True)
            while True:
                data, _ = sock.recvfrom(4096)
                if data and not (len(data) & 1):
                    try:
                        audio_q.put_nowait(data)
                    except queue.Full:
                        pass
        threading.Thread(target=_udp_reader, daemon=True).start()
        return None

    import sounddevice as sd

    def _cb(indata, frames, time_info, status):
        try:
            audio_q.put_nowait(bytes(indata))
        except queue.Full:
            pass

    stream = sd.RawInputStream(
        samplerate=SAMPLE_RATE,
        channels=1,
        dtype="int16",
        blocksize=CHUNK_SAMPLES,
        callback=_cb,
    )
    stream.start()
    print("[voice] Audio input: Computer microphone (sounddevice 16kHz mono)", flush=True)
    return stream


def drain_queue(q: queue.Queue[bytes]) -> None:
    while True:
        try:
            q.get_nowait()
        except queue.Empty:
            break


def main() -> None:
    parser = argparse.ArgumentParser(description="XiaoJu Desk Hands-free Voice Companion")
    parser.add_argument("--input", choices=["mic", "udp"], help="Override config voice.input_mode")
    args = parser.parse_args()

    cfg = load_voice_config()
    input_mode = args.input or cfg.get("input_mode", "mic")
    kws, asr = load_models()
    kws_stream = kws.create_stream()

    audio_q: queue.Queue[bytes] = queue.Queue(maxsize=120)
    sd_stream = start_audio_source(input_mode, int(cfg.get("udp_port", 18092)), audio_q)
    ensure_wake_chime()
    set_voice_state(cfg, "idle", "")
    print("[voice] Ready! Say '小橘子' to wake me up.", flush=True)

    mode = "idle"  # idle | listening | followup
    rec_buf = bytearray()
    preroll: collections.deque[bytes] = collections.deque(maxlen=10)
    history: list[dict] = []
    listen_start = 0.0
    wake_echo_until = 0.0
    speech_started = False
    speech_start_t = 0.0
    last_voice_t = 0.0
    loud_streak = 0

    try:
        while True:
            if mode == "idle":
                try:
                    msg = announce_q.get_nowait()
                    print(f"[voice] Timer announce: {msg}", flush=True)
                    speak_text(msg, cfg)
                    drain_queue(audio_q)
                    set_voice_state(cfg, "idle", "")
                    kws.reset_stream(kws_stream)
                    continue
                except queue.Empty:
                    pass

            try:
                data = audio_q.get(timeout=0.3)
            except queue.Empty:
                now_t = time.time()
                if mode == "listening" and not speech_started and (now_t - listen_start) > 6.0:
                    mode = "idle"
                    set_voice_state(cfg, "idle", "")
                    kws.reset_stream(kws_stream)
                elif mode == "followup" and not speech_started and (now_t - listen_start) > 6.5:
                    mode = "idle"
                    set_voice_state(cfg, "idle", "")
                    kws.reset_stream(kws_stream)
                continue

            now = time.time()
            if mode == "idle":
                preroll.append(data)
                n = len(data) // 2
                samples = [s / 32768.0 for s in struct.unpack(f"<{n}h", data)]
                kws_stream.accept_waveform(SAMPLE_RATE, samples)
                while kws.is_ready(kws_stream):
                    kws.decode_stream(kws_stream)
                    kw = kws.get_result(kws_stream)
                    if kw:
                        print(f"[voice] Wake word detected: {kw}", flush=True)
                        if cfg.get("wake_sound", True):
                            play_audio_file(WAKE_CHIME_PATH, blocking=False)
                        kws.reset_stream(kws_stream)
                        mode = "listening"
                        rec_buf.clear()
                        for ch in preroll:
                            rec_buf.extend(ch)
                        listen_start = now
                        wake_echo_until = now + 0.5
                        speech_started = False
                        speech_start_t = 0.0
                        last_voice_t = now
                        loud_streak = 0
                        set_voice_state(cfg, "listening", "我在听，请说…")
                        break
            else:
                db = pcm_rms_db(data)
                if mode == "followup" and not speech_started:
                    preroll.append(data)
                    if db > -34.0:
                        speech_started = True
                        speech_start_t = now
                        last_voice_t = now
                        rec_buf.clear()
                        for ch in preroll:
                            rec_buf.extend(ch)
                    elif (now - listen_start) >= 6.0:
                        mode = "idle"
                        set_voice_state(cfg, "idle", "")
                        kws.reset_stream(kws_stream)
                    continue

                rec_buf.extend(data)
                in_echo = (mode == "listening") and (not speech_started) and (now < wake_echo_until)
                if not in_echo and db > (-43.0 if speech_started else -35.0):
                    if not speech_started:
                        loud_streak += 1
                        if loud_streak >= 2:
                            speech_started = True
                            speech_start_t = now
                            last_voice_t = now
                    else:
                        last_voice_t = now
                elif not speech_started:
                    loud_streak = 0

                done = (
                    (speech_started and (now - last_voice_t) >= 1.5 and (now - speech_start_t) >= 0.4)
                    or ((now - listen_start) >= 16.0)
                )
                if not done and mode == "listening" and not speech_started and (now - listen_start) >= 5.5:
                    mode = "idle"
                    set_voice_state(cfg, "idle", "")
                    kws.reset_stream(kws_stream)
                    continue

                if done:
                    pcm_bytes = bytes(rec_buf)
                    rec_buf.clear()
                    user_text = transcribe_pcm(asr, pcm_bytes).replace("小橘子", "").strip(" ，。！？,.!?")
                    if len(user_text) < 2:
                        mode = "idle"
                        set_voice_state(cfg, "idle", "")
                        kws.reset_stream(kws_stream)
                        continue

                    print(f"[voice] You: {user_text}", flush=True)
                    set_voice_state(cfg, "thinking", user_text)
                    raw_reply = chat_openai_compat(user_text, history, cfg)
                    end_conv = "[END]" in raw_reply
                    reply = raw_reply.replace("[END]", "").strip()
                    print(f"[voice] XiaoJu: {reply}", flush=True)

                    speak_text(reply, cfg)
                    drain_queue(audio_q)
                    preroll.clear()
                    kws.reset_stream(kws_stream)

                    if end_conv:
                        mode = "idle"
                        set_voice_state(cfg, "idle", "")
                    else:
                        mode = "followup"
                        listen_start = time.time()
                        speech_started = False
                        speech_start_t = 0.0
                        last_voice_t = listen_start
                        set_voice_state(cfg, "listening", "请继续说（6秒内免唤醒）")
    finally:
        if sd_stream is not None:
            sd_stream.stop()
            sd_stream.close()


if __name__ == "__main__":
    main()
