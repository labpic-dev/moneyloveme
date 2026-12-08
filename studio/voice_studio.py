"""ElevenLabs v4 narration timeline builder for Money Love Me Studio.

The remote TTS call is made once per project by prefetch_tts.py. This module
only converts the cached WAV and estimates scene spans from the original script.
No paid API fallback is present here.
"""
from __future__ import annotations
import json
import subprocess
import wave
from pathlib import Path

import numpy as np

PROFILE_NAME = "ElevenLabs v4 · Expressive Thai + Character Dialogue"
VOICE_NAME = "Expressive Thai"
LANGUAGE_CODE = "th"
SR = 48000
LEAD = 0.22
TAIL = 3.0


def _convert_wav(source: Path, destination: Path) -> None:
    command = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(source), "-vn", "-ac", "1", "-ar", str(SR),
        "-c:a", "pcm_s16le", str(destination),
    ]
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode or not destination.exists() or destination.stat().st_size < 1200:
        raise RuntimeError("แปลงเสียง ElevenLabs v4 เป็น WAV 48kHz ไม่สำเร็จ: " + result.stderr[-500:])


def _read_wav(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as audio:
        if audio.getnchannels() != 1 or audio.getframerate() != SR or audio.getsampwidth() != 2:
            raise RuntimeError("รูปแบบเสียงภายในไม่ตรงกับ mono 48kHz PCM16")
        frames = audio.readframes(audio.getnframes())
    return np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0


def _write_wav(path: Path, samples: np.ndarray) -> None:
    clipped = np.clip(samples, -1.0, 1.0)
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(SR)
        audio.writeframes((clipped * 32767).astype("<i2").tobytes())


def _spoken_text(shot: dict) -> str:
    parts = [str(shot.get("tts") or shot.get("say") or "")]
    for line in shot.get("dialogue") or []:
        parts.append(str(line.get("text") or ""))
    return " ".join(" ".join(parts).replace("|", "").split()).strip()


def synthesize_story(project: Path, story: dict, log) -> dict:
    """Create narration.wav and scene timing using one already-cached TTS track."""
    shots = story.get("shots") or []
    if not shots:
        raise RuntimeError("บทนี้ยังไม่มีฉากให้สร้างเสียง")
    full_audio = project / "work" / "narration_source.wav"
    if not full_audio.exists() or full_audio.stat().st_size < 1200:
        raise RuntimeError("ไม่พบเสียง ElevenLabs v4 ที่ดาวน์โหลดไว้ · หยุดโดยไม่เรียก API ซ้ำ")
    texts = [_spoken_text(shot) for shot in shots]
    if any(not text for text in texts):
        raise RuntimeError("มีฉากที่ไม่มีข้อความพากย์")

    work = project / "work"
    converted = work / "narration_source_48k.wav"
    if not converted.exists() or converted.stat().st_mtime < full_audio.stat().st_mtime:
        log("กำลังแปลงเสียงบรรยายรวมเป็น 48kHz")
        _convert_wav(full_audio, converted)

    samples = _read_wav(converted)
    # Trim only leading/trailing near-silence. Preserve all pauses inside the narration.
    active = np.where(np.abs(samples) > 0.0012)[0]
    if not len(active):
        raise RuntimeError("ElevenLabs v4 ส่งเสียงเงียบ ไม่มีเสียงพูด")
    start = max(0, int(active[0]) - int(SR * 0.025))
    end = min(len(samples), int(active[-1]) + int(SR * 0.12))
    samples = samples[start:end]
    speech_duration = len(samples) / SR

    # ElevenLabs v4 receives paragraphs separated by blank lines. Scene spans are
    # estimated proportionally to the exact original text lengths; no scene text is rewritten.
    weights = [max(1, len(text)) for text in texts]
    total_weight = sum(weights)
    cursor_weight = 0
    lines = []
    for weight in weights:
        t0 = LEAD + speech_duration * cursor_weight / total_weight
        cursor_weight += weight
        t1 = LEAD + speech_duration * cursor_weight / total_weight
        lines.append({
            "t0": round(t0, 3),
            "t1": round(t1, 3),
            "spans": [[round(t0, 3), round(t1, 3)]],
        })

    output = np.zeros(int(round((LEAD + speech_duration + TAIL) * SR)), dtype=np.float32)
    at = int(round(LEAD * SR))
    output[at:at + len(samples)] = samples
    peak = float(np.max(np.abs(output))) if len(output) else 0.0
    if peak > 0.96:
        output *= 0.96 / peak

    narration = work / "narration.wav"
    _write_wav(narration, output)
    timeline = {
        "lines": lines,
        "end": lines[-1]["t1"],
        "total": round(len(output) / SR, 3),
        "timing_mode": "single-track-text-weight-estimate",
    }
    (work / "timeline.json").write_text(
        json.dumps(timeline, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    log(f"เสียงพร้อม 1/{len(shots)} track · {len(shots)} ฉาก · ใช้ ElevenLabs v4 เพียง 1 คำขอ")
    return {
        "lines": len(lines),
        "duration": round(len(output) / SR, 2),
        "voice_profile": PROFILE_NAME,
        "provider": "ElevenLabs v4",
        "api_requests": 1,
        "timing_mode": "estimated-by-text-length",
    }


def status() -> dict:
    return {
        "available": (Path("runtime/project/work/narration_source.wav").exists()),
        "profile_ready": True,
        "provider": "ElevenLabs v4",
        "voice": VOICE_NAME,
    }


def ensure_profile(log=None) -> str:
    if log:
        log("ระบบเสียงพร้อมเมื่อดาวน์โหลด ElevenLabs v4 track แล้ว · ไม่มี Google Cloud TTS paid fallback")
    return VOICE_NAME
