#!/usr/bin/env python3
"""Fetch one narration track with a no-key fallback chain.

Primary: Money Love Me Studio Voice Lab (VoxCPM2 by default; other providers only when explicitly selected per character).
Fallback 1: Microsoft Edge Thai neural voice (fixed single speaker).
Fallback 2: local eSpeak NG Thai voice (offline).
The renderer always receives mono 24kHz PCM16 WAV at narration_source.wav.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import subprocess
import wave
from pathlib import Path

import requests

EDGE_VOICE = "th-TH-NiwatNeural"


def _spoken_text(shot: dict) -> str:
    parts = [str(shot.get("tts") or shot.get("say") or "")]
    for line in shot.get("dialogue") or []:
        parts.append(str(line.get("text") or ""))
    return " ".join(" ".join(parts).replace("|", "").split()).strip()


def _valid_wav(path: Path) -> bool:
    try:
        with wave.open(str(path), "rb") as audio:
            return (
                audio.getnchannels() == 1
                and audio.getframerate() == 24000
                and audio.getsampwidth() == 2
                and audio.getnframes() > 12000
            )
    except Exception:
        return False


def _ffmpeg_to_wav(source: Path, destination: Path) -> None:
    result = subprocess.run(
        ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(source),
         "-vn", "-ac", "1", "-ar", "24000", "-c:a", "pcm_s16le", str(destination)],
        capture_output=True, text=True, timeout=180,
    )
    if result.returncode or not _valid_wav(destination):
        raise RuntimeError("แปลงเสียงสำรองเป็น WAV ไม่สำเร็จ: " + result.stderr[-500:])


async def _edge_synthesize(text: str, output: Path) -> None:
    import edge_tts

    mp3 = output.with_name("narration_edge_fallback.mp3")
    communicate = edge_tts.Communicate(
        text=text,
        voice=EDGE_VOICE,
        rate="-3%",
        pitch="-1Hz",
        volume="+0%",
    )
    await communicate.save(str(mp3))
    _ffmpeg_to_wav(mp3, output)
    mp3.unlink(missing_ok=True)


def _espeak_synthesize(text: str, output: Path) -> None:
    executable = shutil.which("espeak-ng")
    if not executable:
        raise RuntimeError("ไม่พบ espeak-ng สำหรับเสียงสำรองแบบออฟไลน์")
    probe = subprocess.run([executable, "--voices=th"], capture_output=True, text=True, timeout=15)
    if probe.returncode or "th" not in probe.stdout.lower():
        raise RuntimeError("espeak-ng ไม่มีชุดเสียงภาษาไทย")
    raw = output.with_name("narration_espeak_fallback.wav")
    result = subprocess.run(
        [executable, "-v", "th", "-s", "148", "-p", "42", "-w", str(raw), text],
        capture_output=True, text=True, timeout=180,
    )
    if result.returncode or not raw.exists() or raw.stat().st_size < 1200:
        raise RuntimeError("eSpeak NG สร้างเสียงภาษาไทยไม่สำเร็จ: " + result.stderr[-400:])
    _ffmpeg_to_wav(raw, output)
    raw.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--project", required=True, type=Path)
    parser.add_argument("--url", required=True)
    parser.add_argument("--job", required=True)
    parser.add_argument("--token", required=True)
    args = parser.parse_args()

    story = json.loads((args.project / "story.json").read_text(encoding="utf-8"))
    shots = story.get("shots") or []
    if not shots:
        raise SystemExit("Story JSON ไม่มี shots")

    output = args.project / "work" / "narration_source.wav"
    output.parent.mkdir(parents=True, exist_ok=True)
    provider_file = args.project / "work" / "narration_provider.txt"
    if output.exists() and _valid_wav(output):
        print("พบเสียงที่ cache ไว้แล้ว · ไม่เรียก TTS ซ้ำ")
        return

    text = "\n\n".join(_spoken_text(shot) for shot in shots if _spoken_text(shot))
    if not text.strip():
        raise SystemExit("Story JSON ไม่มีข้อความพากย์")
    failures: list[str] = []

    # Primary: configured Studio Voice Lab provider (VoxCPM2 by default).
    try:
        response = requests.get(
            args.url.rstrip("/") + "/api/tts/full",
            params={"job": args.job, "token": args.token},
            headers={"User-Agent": "MoneyLoveMeStudio/2.0"},
            timeout=240,
        )
        if not response.ok:
            raise RuntimeError(f"Studio TTS HTTP {response.status_code}: {response.text[:500]}")
        if response.headers.get("content-type", "").split(";")[0] != "audio/wav":
            raise RuntimeError("Studio TTS ไม่ได้ส่งไฟล์ WAV")
        output.write_bytes(response.content)
        if not _valid_wav(output):
            output.unlink(missing_ok=True)
            raise RuntimeError("Google Chirp 3 HD WAV ไม่ผ่านการตรวจสอบ")
        provider = response.headers.get("X-TTS-Provider", "Studio Voice Lab")
        provider_file.write_text(f"Studio Voice Lab · {provider}", encoding="utf-8")
        print(f"เสียงพร้อมจาก {provider} · {len(shots)} ฉาก · 1 track")
        return
    except Exception as exc:
        failures.append("Studio Voice Lab: " + str(exc)[:350])
        output.unlink(missing_ok=True)
        print("TTS หลักไม่พร้อม · เปลี่ยนไปใช้เสียงสำรอง")

    # Fallback 1: one consistent Thai neural narrator, no API key.
    try:
        asyncio.run(_edge_synthesize(text, output))
        if not _valid_wav(output):
            raise RuntimeError("Edge TTS WAV ไม่ผ่านการตรวจสอบ")
        provider_file.write_text(f"Microsoft Edge TTS · {EDGE_VOICE} (fallback)", encoding="utf-8")
        print(f"เสียงสำรองพร้อมจาก Edge TTS · {EDGE_VOICE} · {len(shots)} ฉาก")
        return
    except Exception as exc:
        failures.append("Edge TTS: " + str(exc)[:350])
        output.unlink(missing_ok=True)
        print("Edge TTS ไม่พร้อม · เปลี่ยนไปใช้เสียงออฟไลน์")

    # Fallback 2: local Thai speech, independent of external TTS services.
    try:
        _espeak_synthesize(text, output)
        if not _valid_wav(output):
            raise RuntimeError("eSpeak WAV ไม่ผ่านการตรวจสอบ")
        provider_file.write_text("eSpeak NG · Thai offline fallback", encoding="utf-8")
        print(f"เสียงออฟไลน์ภาษาไทยพร้อม · {len(shots)} ฉาก")
        return
    except Exception as exc:
        failures.append("eSpeak NG: " + str(exc)[:350])
        output.unlink(missing_ok=True)

    raise RuntimeError("สร้างเสียงไม่สำเร็จจากทุกช่องทาง: " + " | ".join(failures))


if __name__ == "__main__":
    main()
