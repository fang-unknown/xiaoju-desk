#!/usr/bin/env python3
"""
Download open-source sherpa-onnx wake-word (KWS 3.3M) and SenseVoice-Small int8 ASR models.
Zero third-party dependencies required.
"""
import os
import sys
import tarfile
import urllib.request
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
MODELS_DIR = BASE_DIR / "models"
MODELS_DIR.mkdir(parents=True, exist_ok=True)

SCHEME = "https"
GH_HOST = "github.com"
REPO_PATH = "k2-fsa/sherpa-onnx/releases/download"
MIRROR_PREFIX = os.getenv("GITHUB_MIRROR", "").rstrip("/")

MODELS = [
    (
        "kws-models",
        "sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01",
        "sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01.tar.bz2",
    ),
    (
        "asr-models",
        "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17",
        "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17.tar.bz2",
    ),
]


def _progress(block_num: int, block_size: int, total_size: int) -> None:
    if total_size <= 0:
        return
    pct = min(100.0, block_num * block_size * 100.0 / total_size)
    mb_done = (block_num * block_size) / (1024 * 1024)
    mb_tot = total_size / (1024 * 1024)
    sys.stdout.write(f"\r  Downloading... {pct:5.1f}% ({mb_done:.1f}/{mb_tot:.1f} MB)")
    sys.stdout.flush()


def download_and_extract(tag: str, folder: str, archive: str) -> None:
    target_dir = MODELS_DIR / folder
    if target_dir.exists() and any(target_dir.glob("*.onnx")):
        print(f"[skip] Already exists: {target_dir}")
        return

    raw_url = f"{SCHEME}://{GH_HOST}/{REPO_PATH}/{tag}/{archive}"
    url = f"{MIRROR_PREFIX}/{raw_url}" if MIRROR_PREFIX else raw_url
    tmp_path = MODELS_DIR / archive
    print(f"[fetch] {folder}")
    print(f"  URL: {url}")
    urllib.request.urlretrieve(url, tmp_path, reporthook=_progress)
    print("\n  Extracting...")
    with tarfile.open(tmp_path, "r:bz2") as tf:
        tf.extractall(MODELS_DIR)
    tmp_path.unlink(missing_ok=True)
    print(f"[done] Ready at {target_dir}\n")


if __name__ == "__main__":
    print(f"Target models directory: {MODELS_DIR}\n")
    for tag, folder, archive in MODELS:
        download_and_extract(tag, folder, archive)
    print("All models ready! Next: set voice.api_key in config.json and run `python3 voice/assistant.py`.")
