#!/usr/bin/env python3
"""Fetch one project-scoped expressive ElevenLabs v4 WAV track; one API request per clip."""
from __future__ import annotations
import argparse
import json
import wave
from pathlib import Path
import requests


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
    if output.exists() and output.stat().st_size > 1200:
        print("พบเสียงที่ cache ไว้แล้ว · ไม่เรียก TTS ซ้ำ")
        return

    response = requests.get(
        args.url.rstrip("/") + "/api/tts/full",
        params={"job": args.job, "token": args.token},
        headers={"User-Agent": "MoneyLoveMeStudio/1.0"},
        timeout=240,
    )
    if not response.ok:
        raise RuntimeError(
            f"ElevenLabs v4 Free ไม่สำเร็จ ({response.status_code}): {response.text[:800]}"
        )
    if response.headers.get("content-type", "").split(";")[0] != "audio/wav":
        raise RuntimeError("TTS endpoint ไม่ได้ส่งไฟล์ WAV กลับมา")
    output.write_bytes(response.content)
    try:
        with wave.open(str(output), "rb") as audio:
            valid = (
                audio.getnchannels() == 1
                and audio.getframerate() == 24000
                and audio.getsampwidth() == 2
                and audio.getnframes() > 12000
            )
    except Exception as exc:
        output.unlink(missing_ok=True)
        raise RuntimeError("ไฟล์เสียง WAV เสียหายหรืออ่านไม่ได้") from exc
    if not valid:
        output.unlink(missing_ok=True)
        raise RuntimeError("WAV ต้องเป็น mono 24kHz PCM16 และมีข้อมูลเสียงจริง")
    print(f"ดาวน์โหลดเสียงบรรยายรวมสำเร็จ · 1 คำขอ · {len(shots)} ฉาก")


if __name__ == "__main__":
    main()
