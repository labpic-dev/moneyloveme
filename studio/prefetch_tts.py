#!/usr/bin/env python3
"""Fetch one narration track from the configured Studio Voice Lab providers only."""
from __future__ import annotations

import argparse
import json
import wave
from pathlib import Path

import requests


def valid_wav(path: Path) -> bool:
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


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--project", required=True, type=Path)
    parser.add_argument("--url", required=True)
    parser.add_argument("--job", required=True)
    parser.add_argument("--token", required=True)
    args = parser.parse_args()

    story = json.loads((args.project / "story.json").read_text(encoding="utf-8"))
    shots = story.get("shots") or []
    if not shots or not any(str(shot.get("say") or "").strip() for shot in shots):
        raise SystemExit("Story JSON ไม่มีบทพูด")

    work = args.project / "work"
    work.mkdir(parents=True, exist_ok=True)
    output = work / "narration_source.wav"
    provider_file = work / "narration_provider.txt"
    if output.exists() and valid_wav(output):
        print("พบเสียงที่ cache ไว้แล้ว · ไม่เรียก TTS ซ้ำ")
        return

    response = requests.get(
        args.url.rstrip("/") + "/api/tts/full",
        params={"job": args.job, "token": args.token},
        headers={"User-Agent": "MoneyLoveMeStudio/2.0"},
        timeout=900,
    )
    if not response.ok:
        raise RuntimeError(
            f"Studio Voice Lab TTS HTTP {response.status_code}: {response.text[:1200]}"
        )
    if response.headers.get("content-type", "").split(";")[0] != "audio/wav":
        raise RuntimeError("Studio Voice Lab ไม่ได้ส่งไฟล์ WAV")
    output.write_bytes(response.content)
    if not valid_wav(output):
        output.unlink(missing_ok=True)
        raise RuntimeError("Voice Lab WAV ไม่ผ่านการตรวจสอบ: ต้องเป็น mono 24kHz PCM16")
    provider = response.headers.get("X-TTS-Provider", "Studio Voice Lab")
    provider_file.write_text(f"Studio Voice Lab · {provider}", encoding="utf-8")
    print(f"เสียงพร้อมจาก {provider} · {len(shots)} ฉาก · 1 track")


if __name__ == "__main__":
    main()
