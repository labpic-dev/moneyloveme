#!/usr/bin/env python3
"""Download one-time project-scoped Thai TTS WAV lines from Money Love Me Studio."""
from __future__ import annotations
import argparse, hashlib, json
from pathlib import Path
import requests
from voice_studio import VOICE_NAME, LANGUAGE_CODE, SPEAKING_RATE

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--project",required=True,type=Path)
    p.add_argument("--url",required=True)
    p.add_argument("--job",required=True)
    p.add_argument("--token",required=True)
    a=p.parse_args()
    story=json.loads((a.project/"story.json").read_text(encoding="utf-8"))
    folder=a.project/"work"/"cloud_tts_lines"
    folder.mkdir(parents=True,exist_ok=True)
    shots=story.get("shots") or []
    if not shots: raise SystemExit("Story JSON ไม่มี shots")
    for i,shot in enumerate(shots,1):
        text=" ".join(str(shot.get("tts") or shot.get("say") or "").replace("|","").split()).strip()
        if not text: raise SystemExit(f"ช็อต {i} ไม่มี say")
        digest=hashlib.sha256((VOICE_NAME+"|"+LANGUAGE_CODE+f"|{SPEAKING_RATE}|"+text).encode("utf-8")).hexdigest()[:14]
        target=folder/f"line_{i:04d}_{digest}.wav"
        if target.exists() and target.stat().st_size>1200: continue
        response=requests.get(a.url.rstrip("/")+"/api/tts/line",params={"job":a.job,"index":i-1,"token":a.token},headers={"User-Agent":"MoneyLoveMeStudio/1.0"},timeout=120)
        if not response.ok: raise RuntimeError(f"Cloud TTS ช็อต {i} ไม่สำเร็จ ({response.status_code}): {response.text[:500]}")
        if len(response.content)<1200 or response.headers.get("content-type","").split(";")[0]!="audio/wav": raise RuntimeError(f"Cloud TTS ช็อต {i} ส่งไฟล์เสียงไม่ถูกต้อง")
        target.write_bytes(response.content)
        print(f"ดาวน์โหลดเสียง {i}/{len(shots)}")
if __name__=="__main__": main()
