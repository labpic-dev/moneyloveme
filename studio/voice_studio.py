"""Google Cloud Text-to-Speech adapter for Money Love Me Studio.

Uses the low-cost Thai Standard voice by default. No local daemon, voice cloning,
Gemini API, or image-generation model is required. Set GOOGLE_CLOUD_TTS_API_KEY.
"""
from __future__ import annotations
import base64
import hashlib
import json
import os
import subprocess
import threading
import urllib.error
import urllib.request
import wave
from pathlib import Path

import numpy as np

PROFILE_NAME = "Google Cloud TTS · Thai Standard-A"
VOICE_NAME = os.environ.get("GOOGLE_CLOUD_TTS_VOICE", "th-TH-Standard-A")
LANGUAGE_CODE = os.environ.get("GOOGLE_CLOUD_TTS_LANGUAGE", "th-TH")
SPEAKING_RATE = float(os.environ.get("GOOGLE_CLOUD_TTS_RATE", "1.0"))
API_KEY = os.environ.get("GOOGLE_CLOUD_TTS_API_KEY", "").strip()
SR = 48000
LEAD = 0.25
GAP = 0.35
TAIL = 4.5
API_URL = "https://texttospeech.googleapis.com/v1/text:synthesize"
_USAGE_LOCK = threading.Lock()


def _api_synthesize(text: str, output: Path) -> None:
    if not API_KEY:
        raise RuntimeError("ยังไม่ได้ตั้งค่า GOOGLE_CLOUD_TTS_API_KEY ใน Environment/Secrets")
    if len(text) > 4500:
        raise RuntimeError("ข้อความต่อฉากยาวเกิน 4,500 ตัวอักษร กรุณาแบ่งฉากให้สั้นลง")
    payload = {
        "input": {"text": text},
        "voice": {"languageCode": LANGUAGE_CODE, "name": VOICE_NAME},
        "audioConfig": {"audioEncoding": "LINEAR16", "sampleRateHertz": 24000, "speakingRate": SPEAKING_RATE},
    }
    req = urllib.request.Request(
        API_URL + "?key=" + API_KEY,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=120) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:1000]
        if exc.code == 403:
            raise RuntimeError("Google Cloud TTS ปฏิเสธคำขอ: ตรวจว่าเปิด Cloud Text-to-Speech API, API key และ Billing แล้ว") from exc
        if exc.code == 429:
            raise RuntimeError("Google Cloud TTS ใช้เกิน quota/rate limit ชั่วคราว กรุณารอสักครู่") from exc
        raise RuntimeError(f"Google Cloud TTS ตอบกลับ {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError("เชื่อมต่อ Google Cloud TTS ไม่สำเร็จ ตรวจอินเทอร์เน็ตของ Runner") from exc
    audio = result.get("audioContent")
    if not audio:
        raise RuntimeError("Google Cloud TTS ไม่ส่ง audioContent กลับมา")
    raw = base64.b64decode(audio)
    if len(raw) < 1200:
        raise RuntimeError("Google Cloud TTS ส่งไฟล์เสียงว่างหรือสั้นผิดปกติ")
    output.parent.mkdir(parents=True, exist_ok=True)
    tmp = output.with_suffix(".tmp.wav")
    tmp.write_bytes(raw)
    # Validate the returned LINEAR16/WAV before promoting it to the cache.
    try:
        with wave.open(str(tmp), "rb") as wav:
            if wav.getnframes() < 100 or wav.getsampwidth() != 2:
                raise ValueError("invalid wav")
    except Exception as exc:
        tmp.unlink(missing_ok=True)
        raise RuntimeError("Google Cloud TTS ส่งเสียงกลับมาในรูปแบบ WAV ที่ไม่ถูกต้อง") from exc
    tmp.replace(output)


def _convert_wav(source: Path, destination: Path):
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(source), "-vn", "-ac", "1", "-ar", str(SR), "-c:a", "pcm_s16le", str(destination)]
    done = subprocess.run(cmd, capture_output=True, text=True)
    if done.returncode != 0 or not destination.exists() or destination.stat().st_size < 1000:
        raise RuntimeError("แปลงไฟล์เสียงจาก Google Cloud TTS ไม่สำเร็จ: " + done.stderr[-500:])


def _read_wav(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as w:
        if w.getnchannels() != 1 or w.getframerate() != SR or w.getsampwidth() != 2:
            raise RuntimeError("รูปแบบเสียงภายในไม่ตรงกับที่ระบบต้องใช้")
        frames = w.readframes(w.getnframes())
    return np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0


def synthesize_story(project: Path, story: dict, log) -> dict:
    """Synthesize each shot, reuse cached lines, then create Cartoon Story Pack timeline."""
    if not shutil_which("ffmpeg"):
        raise RuntimeError("ไม่พบ FFmpeg ในระบบ Render")
    # A remote Cloudflare TTS proxy may pre-populate the raw WAV cache.
    # Only call the direct Google API when a cache line is missing.
    shots = story.get("shots") or []
    if not shots:
        raise RuntimeError("บทนี้ยังไม่มีฉากให้สร้างเสียง")
    texts = []
    for i, shot in enumerate(shots, 1):
        text = re_squash(shot.get("tts") or shot.get("say") or "")
        if not text:
            raise RuntimeError(f"ฉากที่ {i} ไม่มีข้อความสำหรับอ่าน")
        texts.append(text)

    work = project / "work"
    lines_dir = work / "cloud_tts_lines"
    lines_dir.mkdir(parents=True, exist_ok=True)
    audios = []
    for i, text in enumerate(texts, 1):
        digest = hashlib.sha256((VOICE_NAME + "|" + LANGUAGE_CODE + f"|{SPEAKING_RATE}|" + text).encode("utf-8")).hexdigest()[:14]
        raw = lines_dir / f"line_{i:04d}_{digest}.wav"
        clean = lines_dir / f"line_{i:04d}_{digest}_48k.wav"
        if not clean.exists():
            if not raw.exists():
                log(f"กำลังสร้างเสียง Cloud TTS บรรทัด {i}/{len(texts)}")
                _api_synthesize(text, raw)
            _convert_wav(raw, clean)
        audios.append(clean)
        if i % 10 == 0 or i == len(texts):
            log(f"เสียงพร้อม {i}/{len(texts)} บรรทัด")

    lines, pieces = [], []
    cursor = LEAD
    for i, audio in enumerate(audios):
        samples = _read_wav(audio)
        active = np.where(np.abs(samples) > 0.0015)[0]
        if len(active):
            a = max(0, int(active[0]) - int(SR * 0.015))
            b = min(len(samples), int(active[-1]) + int(SR * 0.08))
            samples = samples[a:b]
        duration = len(samples) / SR
        start, end = cursor, cursor + duration
        lines.append({"t0": round(start, 3), "t1": round(end, 3), "spans": [[round(start, 3), round(end, 3)]]})
        pieces.append((int(round(start * SR)), samples))
        cursor = end + GAP
        if i and shots[i].get("chapter"):
            cursor += 0.85

    total = max(cursor - GAP, lines[-1]["t1"]) + TAIL
    output = np.zeros(int(round(total * SR)), dtype=np.float32)
    for at, samples in pieces:
        end = min(len(output), at + len(samples))
        output[at:end] += samples[:end-at]
    peak = float(np.max(np.abs(output))) if len(output) else 0.0
    if peak > 0.96:
        output *= 0.96 / peak
    narration = work / "narration.wav"
    with wave.open(str(narration), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR)
        w.writeframes((np.clip(output, -1, 1) * 32767).astype("<i2").tobytes())
    timeline = {"lines": lines, "end": lines[-1]["t1"], "total": round(total, 3)}
    (work / "timeline.json").write_text(json.dumps(timeline, ensure_ascii=False, indent=2), encoding="utf-8")
    log("สร้างเสียง Google Cloud TTS และจับเวลาตามแต่ละฉากเรียบร้อย")
    return {"lines": len(lines), "duration": round(total, 2), "voice_profile": VOICE_NAME, "provider": "Google Cloud Text-to-Speech"}


def status() -> dict:
    return {"available": bool(API_KEY), "profile_ready": bool(API_KEY), "provider": "Google Cloud TTS", "voice": VOICE_NAME}


def ensure_profile(log=None) -> str:
    if not API_KEY:
        raise RuntimeError("ยังไม่ได้ตั้งค่า GOOGLE_CLOUD_TTS_API_KEY ใน Environment/Secrets")
    if log:
        log(f"Cloud TTS พร้อมใช้งาน · {VOICE_NAME} · ไม่ต้องสร้าง Voice Profile หรือเปิด Mac")
    return VOICE_NAME


def shutil_which(name):
    import shutil
    return shutil.which(name)


def re_squash(text):
    import re
    return re.sub(r"\s+", " ", str(text).replace("|", "")).strip()
